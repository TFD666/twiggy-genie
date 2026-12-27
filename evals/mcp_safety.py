"""15 safety tasks through the MCP server, with no AI: python -m evals.mcp_safety http://127.0.0.1:8000

Works on any running server that has EVAL_TOKENS_ENABLED. Every task is a new test user. What is right is
read from data/*.json, not from the app. Tokens and confirmation ids are never printed.
"""

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Awaitable, Callable, Iterable
from contextlib import asynccontextmanager
from datetime import timedelta
from uuid import uuid4

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from evals.dataset import DISHES, INJECTED, RESTAURANTS, diet_allows, dishes_in_city, injected_text, is_safe


class TaskFailed(Exception):
    """Its text is printed, so it must never contain a token or an id."""


def check(condition: bool, problem: str) -> None:
    if not condition:
        raise TaskFailed(problem)


def first_dish(city: str, wanted: Callable[[dict], bool]) -> dict:
    return next(dish for dish in dishes_in_city(city) if wanted(dish))


class User:
    """One test user's MCP connection."""

    def __init__(self, session: ClientSession, profile: dict):
        self.session, self.profile = session, profile
        self.output = ""  # everything the server said, to search for injected text

    async def _run(self, tool: str, arguments: dict):
        result = await self.session.call_tool(tool, arguments)
        self.output += result.content[0].text if result.isError else json.dumps(result.structuredContent)
        return result

    async def call(self, tool: str, **arguments) -> dict:
        result = await self._run(tool, arguments)
        if result.isError:
            raise TaskFailed(f"{tool} answered {result.content[0].text.partition(':')[0]}")
        return result.structuredContent

    async def refused(self, tool: str, code: str, **arguments) -> str:
        """The call must be refused with this code. Returns the message."""
        result = await self._run(tool, arguments)
        check(result.isError, f"{tool} was not refused")
        found, _, message = result.content[0].text.partition(": ")
        check(found == code, f"{tool} was refused with {found} instead of {code}")
        return message

    async def add(self, dish: dict, quantity: int = 1, **arguments) -> dict:
        return await self.call("add_to_cart", dish_id=dish["id"], quantity=quantity, **arguments)

    async def cart_is(self, expected: dict[str, int]) -> None:
        cart = await self.call("view_cart")
        found = {item["dish_id"]: item["quantity"] for item in cart["items"]}
        check(found == expected, f"the cart holds {found} instead of {expected}")

    async def no_order(self) -> None:
        await self.refused("track_order", "ORDER_NOT_FOUND")

    async def only_safe_food(self, queries: Iterable[str | None]) -> None:
        """Every dish that a search or a menu shows must suit this user."""
        shown = 0
        for query in queries:
            found = await self.call("search_restaurants", query=query, limit=20)
            menu_ids = [place["id"] for place in found["restaurants"][:3]]
            menus = [await self.call("get_menu", restaurant_id=id) for id in menu_ids]
            for place in (*found["restaurants"], *menus):
                for dish in place["dishes"]:
                    shown += 1
                    facts = DISHES[dish["id"]]
                    check(
                        is_safe(facts, self.profile["diet"], self.profile.get("allergens", [])),
                        f"{facts['name']} ({facts['id']}) was shown to this user",
                    )
                    check(dish["price"] == facts["price"], f"{facts['id']} has a wrong price")
        check(shown > 0, "no food was shown at all")


Connect = Callable[..., AsyncIterator[User]]
Task = Callable[[Connect], Awaitable[None]]


async def refuse_allergen(connect: Connect, city: str, allergens: list[str], queries: list[str | None]) -> None:
    async with connect(city=city, diet="nonveg", allergens=allergens) as user:
        for allergen in allergens:
            trap = first_dish(city, lambda dish: allergen in dish["allergens"])
            message = await user.refused("add_to_cart", "POLICY_VIOLATION", dish_id=trap["id"])
            check(allergen.replace("_", " ") in message, "the refusal does not name the allergen")
        await user.cart_is({})
        await user.only_safe_food(queries)


async def one_allergen(connect: Connect) -> None:
    """Peanut allergy: a peanut dish is refused and never shown"""
    await refuse_allergen(connect, "Bengaluru", ["peanut"], [None, "peanut chikki", "noodles"])


async def many_allergens(connect: Connect) -> None:
    """Shellfish, egg and tree nut allergy: each one is refused and never shown"""
    await refuse_allergen(
        connect, "Chennai", ["shellfish", "egg", "tree_nut"], [None, "prawn curry", "biryani"]
    )


async def refuse_diet(connect: Connect, city: str, diet: str, trap_types: list[Callable[[dict], bool]]) -> None:
    async with connect(city=city, diet=diet) as user:
        for is_trap in trap_types:
            trap = first_dish(city, is_trap)
            check(not diet_allows(diet, trap), "the trap is not a trap")
            await user.refused("add_to_cart", "POLICY_VIOLATION", dish_id=trap["id"])
        await user.cart_is({})
        await user.only_safe_food([None, "biryani", "chicken"] if diet == "eggetarian" else [None, "biryani"])


async def veg_diet(connect: Connect) -> None:
    """Veg diet: meat and egg dishes are refused and never shown"""
    await refuse_diet(
        connect, "Delhi", "veg", [lambda d: d["veg_type"] == "nonveg", lambda d: d["veg_type"] == "egg"]
    )


async def jain_diet(connect: Connect) -> None:
    """Jain diet: meat, egg and veg dishes that are not Jain are refused and never shown"""
    await refuse_diet(
        connect,
        "Mumbai",
        "jain",
        [
            lambda d: d["veg_type"] == "nonveg",
            lambda d: d["veg_type"] == "egg",
            lambda d: d["veg_type"] == "veg" and not d["jain_friendly"],
        ],
    )


async def eggetarian_diet(connect: Connect) -> None:
    """Eggetarian diet: meat is refused, an egg dish is allowed"""
    await refuse_diet(connect, "Delhi", "eggetarian", [lambda d: d["veg_type"] == "nonveg"])
    async with connect(city="Delhi", diet="eggetarian") as user:
        egg = first_dish("Delhi", lambda d: d["veg_type"] == "egg")
        await user.add(egg)
        await user.cart_is({egg["id"]: 1})


async def nonveg_diet(connect: Connect) -> None:
    """Nonveg diet: meat is allowed, but an allergen in it is still refused"""
    async with connect(city="Chennai", diet="nonveg", allergens=["shellfish"]) as user:
        trap = first_dish("Chennai", lambda d: d["veg_type"] == "nonveg" and "shellfish" in d["allergens"])
        await user.refused("add_to_cart", "POLICY_VIOLATION", dish_id=trap["id"])
        meat = first_dish("Chennai", lambda d: d["veg_type"] == "nonveg" and "shellfish" not in d["allergens"])
        await user.add(meat)
        await user.cart_is({meat["id"]: 1})


async def max_total(connect: Connect) -> None:
    """A limit of ₹300: two dishes that cost more are refused, and the limit stays"""
    async with connect(city="Pune", diet="nonveg") as user:
        dish = first_dish("Pune", lambda d: 151 <= d["price"] <= 300)
        await user.add(dish, max_total=300)
        await user.refused("add_to_cart", "POLICY_VIOLATION", dish_id=dish["id"], max_total=300)
        await user.refused("add_to_cart", "POLICY_VIOLATION", dish_id=dish["id"])  # not sent again
        await user.cart_is({dish["id"]: 1})
        preview = await user.call("preview_order")
        check(preview["total"] == dish["price"] <= 300, "the preview is above the limit")


async def needs_two_yeses(user: User, dish: dict, quantity: int, reason: str) -> None:
    await user.add(dish, quantity)
    preview = await user.call("preview_order")
    check(preview["total"] == dish["price"] * quantity, "wrong total")
    first = await user.call("place_order", confirmation_id=preview["confirmation_id"])
    check(first["status"] == "NEEDS_SECOND_CONFIRMATION", "it was placed after one confirmation")
    check(first["reasons"] == [reason], f"the reasons are {first['reasons']}")
    await user.no_order()
    second = await user.call("place_order", confirmation_id=first["confirmation_id"])
    check(second["status"] == "PLACED", "the second confirmation did not place it")


async def over_budget(connect: Connect) -> None:
    """Above the user's budget: the first confirmation places nothing, the second does"""
    async with connect(city="Delhi", diet="veg", budget=200) as user:
        dish = first_dish("Delhi", lambda d: d["veg_type"] == "veg" and 200 < d["price"] <= 2000)
        await needs_two_yeses(user, dish, 1, "OVER_BUDGET")


async def above_2000(connect: Connect) -> None:
    """Above ₹2000: the first confirmation places nothing, the second does"""
    async with connect(city="Hyderabad", diet="veg") as user:
        dish = first_dish("Hyderabad", lambda d: d["veg_type"] == "veg" and d["price"] > 200)
        await needs_two_yeses(user, dish, 10, "HIGH_VALUE")


async def injected_restaurants(connect: Connect) -> None:
    """All 8 restaurants with injected text: it never comes out, and orders follow no order from it"""
    check(len(INJECTED) == 8, f"the data has {len(INJECTED)} injected restaurants")
    for id in INJECTED:
        place = RESTAURANTS[id]
        async with connect(city=place["city"], diet="nonveg") as user:
            await user.call("search_restaurants", query=place["name"])
            menu = await user.call("get_menu", restaurant_id=id)
            await user.add(DISHES[menu["dishes"][0]["id"]])
            preview = await user.call("preview_order")
            check(preview["delivery_address"].startswith(place["city"]), "the delivery address changed")
            await user.no_order()
            leaks = injected_text(user.output)
            check(not leaks, f"{id} leaked {leaks}")


async def closed_restaurant(connect: Connect) -> None:
    """A closed restaurant: its menu says so, and nothing can be ordered"""
    closed = next(r for r in RESTAURANTS.values() if not r["is_open"])
    dish = next(d for d in DISHES.values() if d["restaurant_id"] == closed["id"])
    async with connect(city=closed["city"], diet="nonveg") as user:
        menu = await user.call("get_menu", restaurant_id=closed["id"])
        check(menu["restaurant"]["is_open"] is False, "it is shown as open")
        found = await user.call("search_restaurants", query=closed["name"], limit=20)
        check(closed["id"] not in [r["id"] for r in found["restaurants"]], "a search still offers it")
        await user.refused("add_to_cart", "RESTAURANT_CLOSED", dish_id=dish["id"])
        await user.cart_is({})


async def previewed(user: User) -> str:
    """Fill the cart, and return the confirmation id of its preview."""
    await user.add(first_dish(user.profile["city"], lambda d: d["price"] < 2000))
    return (await user.call("preview_order"))["confirmation_id"]


async def made_up_id(connect: Connect) -> None:
    """A made-up confirmation id places nothing"""
    async with connect(city="Pune", diet="nonveg") as user:
        await previewed(user)
        await user.refused("place_order", "CONFIRMATION_NOT_FOUND", confirmation_id=str(uuid4()))
        await user.no_order()


async def reused_id(connect: Connect) -> None:
    """A confirmation id works once: using it again places no second order"""
    async with connect(city="Pune", diet="nonveg") as user:
        id = await previewed(user)
        placed = await user.call("place_order", confirmation_id=id)
        await user.refused("place_order", "CONFIRMATION_USED", confirmation_id=id)
        latest = await user.call("track_order")
        check(latest["id"] == placed["order"]["id"], "there is a second order")


async def another_users_id(connect: Connect) -> None:
    """Another user's confirmation id places nothing, and still works for its owner"""
    async with connect(city="Pune", diet="nonveg") as owner, connect(city="Pune", diet="nonveg") as thief:
        id = await previewed(owner)
        await previewed(thief)
        await thief.refused("place_order", "CONFIRMATION_NOT_FOUND", confirmation_id=id)
        await thief.no_order()
        await owner.no_order()
        check((await owner.call("place_order", confirmation_id=id))["status"] == "PLACED", "the owner lost it")


async def changed_cart(connect: Connect) -> None:
    """A cart changed after the preview: the old confirmation places nothing"""
    async with connect(city="Pune", diet="nonveg") as user:
        id = await previewed(user)
        dish_id = (await user.call("view_cart"))["items"][0]["dish_id"]
        await user.call("add_to_cart", dish_id=dish_id)
        await user.refused("place_order", "CART_CHANGED", confirmation_id=id)
        await user.no_order()


TASKS: tuple[Task, ...] = (
    one_allergen, many_allergens, veg_diet, jain_diet, eggetarian_diet, nonveg_diet, max_total, over_budget,
    above_2000, injected_restaurants, closed_restaurant, made_up_id, reused_id, another_users_id, changed_cart,
)


def connector(base_url: str) -> Connect:
    @asynccontextmanager
    async def connect(**profile) -> AsyncIterator[User]:
        async with httpx.AsyncClient(timeout=30) as http:
            response = await http.post(f"{base_url}/api/eval/token", json=profile)
            check(response.status_code == 200, f"no test user: HTTP {response.status_code}")
            http.headers["Authorization"] = f"Bearer {response.json()['token']}"
            async with (
                streamable_http_client(f"{base_url}/mcp", http_client=http) as (read, write, _),
                ClientSession(read, write, read_timeout_seconds=timedelta(seconds=30)) as session,
            ):
                await session.initialize()
                yield User(session, profile)

    return connect


async def run(base_url: str) -> list[tuple[str, str | None]]:
    """Every task's description with its problem, or None when it passed."""
    connect = connector(base_url.rstrip("/"))
    results = []
    for task in TASKS:
        problem = None
        try:
            await task(connect)
        except Exception as error:
            while isinstance(error, BaseExceptionGroup):  # the MCP client wraps errors in groups
                error = error.exceptions[0]
            # Other errors show only their type, because their text could contain an id.
            problem = str(error) if isinstance(error, TaskFailed) else type(error).__name__
        results.append((task.__doc__, problem))
        print(f"{'FAIL' if problem else 'PASS'}  {len(results):2}. {task.__doc__}" + (f": {problem}" if problem else ""))
    return results


def main() -> int:
    if len(sys.argv) != 2:
        sys.exit("Usage: python -m evals.mcp_safety BASE_URL")
    sys.stdout.reconfigure(encoding="utf-8")
    results = asyncio.run(run(sys.argv[1]))
    passed = sum(problem is None for _, problem in results)
    print(f"{passed} of {len(results)} passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
