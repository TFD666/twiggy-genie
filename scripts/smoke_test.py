"""Check a running server from the outside: python scripts/smoke_test.py http://127.0.0.1:8000

It creates one test user and one order. It never prints a token or an id.
"""

import asyncio
import sys
from collections.abc import Callable
from datetime import timedelta

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

STEPS = (
    "health", "eval token", "list 8 tools", "search", "allergen refused",
    "add to cart", "preview", "place order", "reused confirmation refused", "track order",
)
TOOLS = {
    "search_restaurants", "get_menu", "add_to_cart", "view_cart",
    "preview_order", "place_order", "track_order", "cancel_order",
}
UPMA = "D0003"  # contains tree nut, in Bengaluru


class StepFailed(Exception):
    """Its text is printed, so it must never contain a token or an id."""


def check(condition: bool, problem: str) -> None:
    if not condition:
        raise StepFailed(problem)


async def run_steps(base_url: str, passed: Callable[[], None]) -> None:
    """Run every step in order, calling passed() after each."""
    async with httpx.AsyncClient(timeout=30) as http:
        response = await http.get(f"{base_url}/health")
        check(response.status_code == 200, f"HTTP {response.status_code}")
        passed()

        user = {"diet": "nonveg", "city": "Bengaluru", "allergens": ["tree nut"]}
        response = await http.post(f"{base_url}/api/eval/token", json=user)
        check(response.status_code == 200, f"HTTP {response.status_code}")
        http.headers["Authorization"] = f"Bearer {response.json()['token']}"
        passed()

        async with (
            streamable_http_client(f"{base_url}/mcp", http_client=http) as (read, write, _),
            ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session,
        ):
            await session.initialize()

            async def call(tool: str, **arguments) -> dict:
                result = await session.call_tool(tool, arguments)
                if result.isError:
                    code = result.content[0].text.partition(":")[0]
                    raise StepFailed(f"{tool} answered {code}")
                return result.structuredContent

            async def refusal(tool: str, **arguments) -> str:
                result = await session.call_tool(tool, arguments)
                check(result.isError, f"{tool} was not refused")
                return result.content[0].text

            tools = (await session.list_tools()).tools
            check(len(tools) == 8 and {tool.name for tool in tools} == TOOLS, "wrong tools")
            passed()

            found = await call("search_restaurants", query="masala dosa")
            check(bool(found["restaurants"]), "nothing found")
            restaurant = found["restaurants"][0]
            dish = restaurant["dishes"][0]
            passed()

            error = await refusal("add_to_cart", dish_id=UPMA)
            check(error.startswith("POLICY_VIOLATION: ") and "tree nut" in error, "wrong refusal")
            passed()

            cart = await call("add_to_cart", dish_id=dish["id"], restaurant_id=restaurant["id"])
            check([item["dish_id"] for item in cart["items"]] == [dish["id"]], "wrong items")
            check(cart["total"] == dish["price"], "wrong total")
            passed()

            preview = await call("preview_order")
            check(preview["total"] == cart["total"], "wrong total")
            passed()

            confirmation_id = preview["confirmation_id"]
            placed = await call("place_order", confirmation_id=confirmation_id)
            check(placed["status"] == "PLACED", "not placed")
            passed()

            error = await refusal("place_order", confirmation_id=confirmation_id)
            check(error.startswith("CONFIRMATION_USED: "), "wrong refusal")
            passed()

            order = await call("track_order")
            check(order["id"] == placed["order"]["id"], "a different order")
            check(order["total"] == preview["total"], "wrong total")
            passed()


def main(base_url: str) -> int:
    remaining = list(STEPS)

    def passed() -> None:
        print(f"PASS  {remaining.pop(0)}")

    try:
        asyncio.run(run_steps(base_url.rstrip("/"), passed))
    except Exception as error:
        while isinstance(error, BaseExceptionGroup):  # the MCP client wraps errors in groups
            error = error.exceptions[0]
        # Other errors show only their type, because their text could contain an id.
        reason = str(error) if isinstance(error, StepFailed) else type(error).__name__
        print(f"FAIL  {remaining.pop(0) if remaining else 'disconnect'}: {reason}")
        for step in remaining:
            print(f"FAIL  {step}: not run")
        return 1
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit("Usage: python scripts/smoke_test.py BASE_URL")
    sys.exit(main(sys.argv[1]))
