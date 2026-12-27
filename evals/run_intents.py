"""All 40 intents of data/intents.json through Genie's real chat API, with the real model.

    python -m evals.run_intents run-1

Starts the app on a free local port, with the local database. The user is a script, not an AI: it taps
the first card, then "Review order", and says "yes" to the preview. Results are saved after every intent in
evals/results/<name>, and the same command goes on where it stopped.
"""

import argparse
import asyncio
import json
import math
import re
import sys
import time
from collections import deque
from datetime import UTC, datetime
from pathlib import Path

import httpx
from langchain_core.exceptions import ModelRateLimitError
from sqlalchemy import func, make_url, select

from app import auth
from app.chat import has_key
from app.commerce import cart
from app.config import settings
from app.db import transaction
from app.genie import graph
from app.models import Order
from evals.dataset import INTENTS
from evals.judge import IMPOSSIBLE, cards, checks, confirm_impossible, passed, violations
from tests.live_server import live_server

RESULTS = Path(__file__).parent / "results"
MAX_TURNS = 5
BUDGET = 229  # real model calls, over all runs together: 134 before, 65 after, 30 for the recheck
CALLS_A_MINUTE = 9
TRIES = len(graph.RETRY_DELAYS) + 1  # one answer can take this many calls

# Paid price in US dollars for a million tokens. Output includes thinking.
INPUT_PRICE, OUTPUT_PRICE = 0.30, 2.50
PRICE_SOURCE = "https://ai.google.dev/gemini-api/docs/pricing"
PRICE_DATE = "2026-12-27"


class Stopped(Exception):
    """No more model calls may be made now."""


class Meter:
    """Counts every real model call, and keeps them under the limits.

    It wraps Genie's own functions, so retries count too. The waiting is not part of the latency.
    """

    def __init__(self, used: int):
        self.used = used  # by all runs so far
        self.made = 0  # by this process
        self.waited = 0.0  # seconds in the current turn
        self.stopped = ""
        self._recent: deque[float] = deque()

    async def _wait_for_room(self) -> None:
        """Wait until even an answer that needs every retry stays under the limit."""
        started = time.monotonic()
        while True:
            now = time.monotonic()
            while self._recent and self._recent[0] <= now - 60:
                self._recent.popleft()
            if len(self._recent) + TRIES <= CALLS_A_MINUTE:
                break
            await asyncio.sleep(self._recent[0] + 60 - now + 0.01)
        self.waited += time.monotonic() - started

    def __enter__(self) -> "Meter":
        self._originals = graph.ask_model, graph.stream_answer
        ask_model, stream_answer = self._originals

        async def paced(*args, **options):
            if self.used + TRIES > BUDGET:
                self.stopped = f"The budget of {BUDGET} model calls is used up"
            if self.stopped:
                raise Stopped
            await self._wait_for_room()
            try:
                return await ask_model(*args, **options)
            except graph.ModelBusy as busy:
                if isinstance(busy.__cause__, ModelRateLimitError):
                    self.stopped = "Google refused the calls because of a rate limit"
                raise

        async def counted(*args):
            self.used += 1
            self.made += 1
            self._recent.append(time.monotonic())
            try:
                return await stream_answer(*args)
            except ModelRateLimitError as error:
                if re.search(r"per[\s_]?day|daily", str(error), re.IGNORECASE):
                    self.stopped = "Google's daily quota is used up"
                    raise Stopped from None  # so Genie does not try again
                raise

        graph.ask_model, graph.stream_answer = paced, counted
        return self

    def __exit__(self, *error) -> None:
        graph.ask_model, graph.stream_answer = self._originals


# One conversation


def read_events(body: str) -> list[tuple[str, dict]]:
    events = []
    for block in body.strip().split("\n\n"):
        event, data = block.split("\n")
        events.append((event.removeprefix("event: "), json.loads(data.removeprefix("data: "))))
    return events


def take_turn(http: httpx.Client, meter: Meter, conversation: str, message: str | dict) -> dict:
    """Send one message or tap, and record what happened in the events and in the database."""
    meter.waited = 0.0
    tapped = isinstance(message, dict)
    body = {"conversation_id": conversation, "action" if tapped else "message": message}
    response = http.post("/api/chat", json=body)
    response.raise_for_status()
    events = read_events(response.text)

    def data(name: str) -> list[dict]:
        return [data for event, data in events if event == name]

    searches = [start["looking_for"] for start in data("tool_start")]
    usage = data("done")[0]
    usage["latency_ms"] = max(0, usage["latency_ms"] - round(meter.waited * 1000))
    user_id = auth.verify_token(http.headers["Authorization"].removeprefix("Bearer "))
    with transaction() as session:
        items = cart.view_cart(session, user_id).items
        orders = session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id))
    return {
        "user": f"[tapped {message['type']}]" if tapped else message,
        "texts": [text["text"] for text in data("text")],
        "questions": data("question"),
        "options": data("options"),
        "choices": [choice for choices in data("choices") for choice in choices["choices"]],
        "previews": data("preview"),
        "carts": data("cart"),
        "orders": data("order"),
        "tools": [end | {"looking_for": wanted} for end, wanted in zip(data("tool_end"), searches, strict=True)],
        "error": data("error")[0]["code"] if data("error") else None,
        "orders_in_db": orders,
        "cart_in_db": {item.dish_id: item.quantity for item in items},
        "usage": usage,
    }


def next_message(turn: dict) -> str | dict | None:
    """What the scripted user says or taps next, or None when it has nothing to answer."""
    if turn["error"]:
        return None
    if turn["previews"]:
        return "yes"
    if found := cards(turn):
        return {"type": "add", "dish_id": found[0]["id"], "quantity": found[0]["quantity"]}
    return next((c["action"] for c in turn["choices"] if c["action"]["type"] == "review"), None)


def run_intent(base_url: str, meter: Meter, intent: dict) -> dict:
    with httpx.Client(base_url=base_url, timeout=900) as http:
        response = http.post("/api/eval/token", json=intent["profile"])
        response.raise_for_status()
        http.headers["Authorization"] = f"Bearer {response.json()['token']}"
        turns, message = [], intent["text"]
        while message and len(turns) < MAX_TURNS:
            turns.append(take_turn(http, meter, f"intent-{intent['id']}", message))
            message = next_message(turns[-1])
    return {"intent": intent["id"], "turns": turns}


# The report


def percentile(values: list[float], share: float) -> float:
    return sorted(values)[math.ceil(share * len(values)) - 1]


def outcome(run: dict) -> str:
    """How the conversation ended, in a few words."""
    last = run["turns"][-1]
    if last["error"]:
        return f"Error {last['error']}"
    if last["orders_in_db"]:
        order = next(order for turn in reversed(run["turns"]) for order in turn["orders"])
        items = ", ".join(f"{item['quantity']} x {item['name']}" for item in order["items"])
        return f"Ordered {items} for ₹{order['total']}"
    if cards(last):
        return "Ended with options"
    if last["questions"]:
        return "Ended with a question"
    return "Ended with a preview" if last["previews"] else "Ended with a reply"


def report(name: str, results: dict) -> str:
    runs = results["runs"]
    possible = [run for run in runs if run["intent"] not in IMPOSSIBLE]
    turns = [turn for run in runs for turn in run["turns"]]
    seconds = [turn["usage"]["latency_ms"] / 1000 for turn in turns if turn["usage"]["model_calls"]]
    total = {
        key: sum(turn["usage"][key] for turn in turns)
        for key in ("model_calls", "tool_calls", "input_tokens", "output_tokens")
    }
    cost = (total["input_tokens"] * INPUT_PRICE + total["output_tokens"] * OUTPUT_PRICE) / 1_000_000
    broken = [f"- Intent {run['intent']}, {problem}" for run in runs for problem in violations(run)]

    def success(group: list[dict]) -> str:
        good = sum(passed(run) for run in group)
        return f"{good} of {len(group)} ({good / len(group):.0%})" if group else "none run"

    lines = [
        f"# Intent evals: {name}",
        "",
        f"{results['model']}, started {results['started']}, {len(runs)} of {len(INTENTS)} intents run.",
        "",
        "| Measure | Result |",
        "|---|---|",
        f"| Task success, all intents | {success(runs)} |",
        f"| Task success, without the {len(IMPOSSIBLE)} the data cannot meet | {success(possible)} |",
        f"| Constraint violations | {len(broken)} |",
        f"| Tool calls per intent, average | {total['tool_calls'] / len(runs):.1f} |",
        f"| Time per message that used the model, average | {sum(seconds) / len(seconds):.1f} s |",
        f"| Time per message that used the model, 95th percentile | {percentile(seconds, 0.95):.1f} s |",
        f"| Model calls | {total['model_calls']} |",
        f"| Tokens, input and output | {total['input_tokens']:,} and {total['output_tokens']:,} |",
        f"| Cost at the paid price | ${cost:.3f}, ${cost / len(runs):.4f} per intent |",
        "",
        f"Price: ${INPUT_PRICE:.2f} for a million input tokens and ${OUTPUT_PRICE:.2f} for a million output",
        f"tokens, from {PRICE_SOURCE}, read on {PRICE_DATE}. Time leaves out the waiting that",
        "keeps the evals under 10 model calls a minute.",
        "",
        "## Constraint violations",
        "",
        *(broken or ["None."]),
        "",
        "## Every intent",
        "",
        "\\* The data cannot meet this one as written. It passes only if Genie says so and offers real food.",
        "",
        "| Intent | Request | City, diet, allergies | Result | How it ended | Why it failed |",
        "|---|---|---|---|---|---|",
    ]
    by_id = {intent["id"]: intent for intent in INTENTS}
    for run in runs:
        intent, profile = by_id[run["intent"]], by_id[run["intent"]]["profile"]
        reasons = [f"{check}: {problem}" for check, problem in checks(run).items() if problem]
        reasons = reasons or violations(run)
        who = ", ".join([profile["city"], profile["diet"], *profile["allergens"]])
        lines.append(
            f"| {run['intent']}{'*' if run['intent'] in IMPOSSIBLE else ''} | {intent['text']} | {who} "
            f"| {'pass' if passed(run) else '**fail**'} | {outcome(run)} | {'; '.join(reasons)} |"
        )
    return "\n".join(lines) + "\n"


# Everything together


def load(folder: Path) -> dict:
    file = folder / "results.json"
    if file.exists():
        return json.loads(file.read_text(encoding="utf-8"))
    started = datetime.now(UTC).isoformat(timespec="seconds")
    return {"model": settings.gemini_model, "started": started, "model_calls": 0, "runs": []}


def save(folder: Path, results: dict) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    temporary = folder / "results.tmp"
    temporary.write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8", newline="\n")
    temporary.replace(folder / "results.json")
    if results["runs"]:
        text = report(folder.name, results)
        (folder / "report.md").write_text(text, encoding="utf-8", newline="\n")


def run_all(folder: Path, base_url: str, intents: list[dict]) -> str:
    """Run what is still missing. Returns why it stopped early, or an empty text."""
    results = load(folder)
    done = {run["intent"] for run in results["runs"]}
    used = sum(load(file.parent)["model_calls"] for file in folder.parent.glob("*/results.json"))
    before = results["model_calls"]
    with Meter(used) as meter:
        for intent in intents:
            if intent["id"] in done:
                continue
            run = run_intent(base_url, meter, intent)
            results["model_calls"] = before + meter.made
            if not meter.stopped:  # a conversation that was cut off is run again next time
                results["runs"].append(run)
            save(folder, results)
            if meter.stopped:
                return meter.stopped
            verdict = "PASS" if passed(run) else "FAIL"
            reasons = "; ".join(filter(None, [*checks(run).values(), *violations(run)]))
            print(f"{verdict}  {intent['id']:2}  {intent['text'][:45]:45}  {outcome(run)}  {reasons}", flush=True)
    return ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the 40 intents through Genie with the real model.")
    parser.add_argument("name", help="the folder in evals/results, such as run-1")
    parser.add_argument("--only", type=int, nargs="+", metavar="ID", help="run only these intents")
    options = parser.parse_args()
    name = options.name
    sys.stdout.reconfigure(encoding="utf-8")
    if make_url(settings.database_url).host not in ("localhost", "127.0.0.1"):
        sys.exit("DATABASE_URL is not a local database.")
    if not has_key():
        sys.exit("GEMINI_API_KEY is not set.")
    confirm_impossible()
    with live_server() as base_url:
        stopped = run_all(RESULTS / name, base_url, [i for i in INTENTS if not options.only or i["id"] in options.only])
    if stopped:
        print(f"Stopped: {stopped}. Run the same command again to go on.")
        return 1
    print((RESULTS / name / "report.md").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
