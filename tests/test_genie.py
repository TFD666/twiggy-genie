"""Genie with a scripted model, against the real server, MCP tools and database. No Gemini calls."""

import ast
import base64
import json
import logging
import socket
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi.testclient import TestClient
from langchain_core.exceptions import ModelRateLimitError
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from pydantic import SecretStr
from sqlalchemy import func, select, text, update

from app import api, auth, chat, main
from app.commerce import cart, orders
from app.commerce.simulator import advance_due_orders
from app.config import settings
from app.db import transaction
from app.genie import graph
from app.genie.rules import (
    allowed_max_total,
    ends_in_question,
    is_clear_no,
    is_clear_yes,
    is_vague,
    needs_cart,
    stated_limit,
)
from app.models import Confirmation, Dish, Order, Restaurant, User
from app.profile import add_restriction
from tests.live_server import live_server

pytestmark = pytest.mark.usefixtures("seeded_db")

DOSA = "D0001"  # R001 in Bengaluru, 343, veg, no allergens
IDLI = "D0005"  # R001, 286, veg
UPMA = "D0003"  # R001, 343, veg, gluten and tree_nut
CHICKEN = "D0002"  # R001, 286, nonveg
SEEN = {DOSA, IDLI, UPMA, CHICKEN}
was_chosen = graph.was_chosen
create_real_model = chat.create_model.__wrapped__  # without its cache
NO_TLS = {"verify": False}  # plain local HTTP, so loading certificates would only cost time


# A scripted model


def calls(*wanted: tuple[str, dict], text: str = "") -> AIMessage:
    """The model asks for these tools."""
    return AIMessage(
        text,
        tool_calls=[
            {"name": name, "args": args, "id": str(uuid4()), "type": "tool_call"}
            for name, args in wanted
        ],
        usage_metadata={"input_tokens": 100, "output_tokens": 10, "total_tokens": 110},
    )


ADD_DOSA = ("add_to_cart", {"dish_id": DOSA, "quantity": 1, "mode": "set"})
REASON = "A crisp dosa, because it is quick."
PREVIEW = ("preview_order", {"reason": REASON})


class ScriptedModel:
    """Streams the scripted answers in order, and remembers everything it was sent.

    An answer is a message, an error, or (text, error) for a reply that breaks after some text.
    """

    def __init__(self):
        self.script = []
        self.tools = []  # the tool names offered on each call
        self.options = []
        self.inputs = []

    def bind_tools(self, tools, **options):
        self.tools.append([tool["name"] for tool in tools])
        self.options.append(options)
        self.inputs.append(json.dumps(tools))
        return self

    async def astream(self, messages):
        self.inputs.append("\n".join(message.model_dump_json() for message in messages))
        self.messages = messages
        answer, error = self.script.pop(0), None
        if isinstance(answer, tuple):
            answer, error = AIMessage(answer[0]), answer[1]
        if isinstance(answer, Exception):
            raise answer
        for piece in answer.content.split(" ") if answer.content else []:
            yield AIMessageChunk(piece + " ")
        if error:
            raise error
        for index, call in enumerate(answer.tool_calls):
            chunk = {"name": call["name"], "args": json.dumps(call["args"]), "id": call["id"], "index": index}
            yield AIMessageChunk("", tool_call_chunks=[chunk])
        yield AIMessageChunk("", usage_metadata=answer.usage_metadata)


class Server:
    def __enter__(self):
        self._running = live_server()
        self.url = self._running.__enter__()
        return self

    def __exit__(self, *error):
        self._running.__exit__(None, None, None)

    def restart(self):
        self.__exit__()
        self.__enter__()


@pytest.fixture(scope="module")
def server(seeded_db):
    with Server() as server:
        yield server


class Chat:
    """One user's conversation."""

    def __init__(self, server, conversation="c1", token=None, **profile):
        self.server, self.conversation = server, conversation
        body = {"diet": "nonveg", "city": "Bengaluru"} | profile
        self.token = token or httpx.post(f"{server.url}/api/eval/token", json=body, **NO_TLS).json()["token"]
        self.user_id = auth.verify_token(self.token)
        self.headers = {"Authorization": f"Bearer {self.token}"}
        self.output = ""

    def post(self, message):
        """Send a text, or a dict for a tapped card or button."""
        kind = "action" if isinstance(message, dict) else "message"
        body = {"conversation_id": self.conversation, kind: message}
        return httpx.post(
            f"{self.server.url}/api/chat", json=body, headers=self.headers, timeout=60, **NO_TLS
        )

    def send(self, message) -> dict:
        """Send a message. Returns {event: [data, ...]}."""
        response = self.post(message)
        assert response.status_code == 200, response.text
        self.output += response.text
        events = {}
        for block in response.text.strip().split("\n\n"):
            event, data = block.split("\n")
            data = json.loads(data.removeprefix("data: "))
            events.setdefault(event.removeprefix("event: "), []).append(data)
        assert len(events["done"]) == 1 and response.text.rstrip().rfind("event: done") > 0
        return events

    def history(self) -> dict:
        url = f"{self.server.url}/api/chat/{self.conversation}"
        response = httpx.get(url, headers=self.headers, **NO_TLS)
        assert response.status_code == 200, response.text
        self.output += response.text
        return response.json()

    def cart(self) -> dict:
        with transaction() as session:
            return {i.dish_id: i.quantity for i in cart.view_cart(session, self.user_id).items}

    def orders(self) -> int:
        with transaction() as session:
            query = select(func.count()).select_from(Order).where(Order.user_id == self.user_id)
            return session.scalar(query)

    def confirmation_ids(self) -> list[str]:
        with transaction() as session:
            query = select(Confirmation.id).where(Confirmation.user_id == self.user_id)
            return [str(id) for id in session.scalars(query)]


@pytest.fixture
def model(monkeypatch):
    model = ScriptedModel()
    monkeypatch.setattr(chat, "create_model", lambda: model)
    monkeypatch.setattr(settings, "gemini_api_key", SecretStr("not-a-real-key"))
    monkeypatch.setattr(graph, "RETRY_DELAYS", (0, 0))
    # As if cards had shown these four. tests/test_options.py tests the rule itself, without this.
    monkeypatch.setattr(
        graph, "was_chosen", lambda state, args: args.get("dish_id") in SEEN or was_chosen(state, args)
    )
    api.eval_limiter.clear()
    api.demo_limiter.clear()
    chat.chat_limiter.clear()
    chat.site_limiter.clear()
    return model


@pytest.fixture
def new_chat(server, model, caplog):
    """Creates conversations. Afterwards, every test checks that nothing secret got out."""
    chats = []

    def create(**options) -> Chat:
        chats.append(Chat(server, **options))
        return chats[-1]

    yield create
    for one in chats:
        one.history()  # also creates the checkpoint tables, for tests that never chat
        seen = one.output + "\n".join(model.inputs) + caplog.text
        assert one.token not in seen
        assert not [id for id in one.confirmation_ids() if id in seen]
        assert "confirmation_id" not in one.output + "\n".join(model.inputs)
        with transaction() as session:
            for table, column in (
                ("checkpoints", "checkpoint::text || metadata::text"),
                ("checkpoint_blobs", "encode(blob, 'escape')"),
                ("checkpoint_writes", "encode(blob, 'escape')"),
            ):
                query = f"SELECT count(*) FROM twiggy.{table} WHERE strpos({column}, :token) > 0"
                assert session.scalar(text(query), {"token": one.token}) == 0


# Pure rules


@pytest.mark.parametrize(
    "message",
    [
        "yes", "y", "yes please", "yeah", "yep", "confirm", "confirm order", "place it",
        "place the order", "go ahead", "haan", "haan ji", "ha", "ji haan", "order kar do",
        "YES!", " Yes, please. ", "Go  ahead!!", "haan-ji", "yes 👍",
        "हाँ", "हां।", "जी हाँ", "हाँ जी!",
    ],
)
def test_clear_yes(message):
    assert is_clear_yes(message) and not is_clear_no(message)


@pytest.mark.parametrize(
    "message",
    [
        "ok", "okay", "yes but make it two", "yes and add a coke", "no", "yes no", "sure", "",
        "not yes", "yess", "confirm address", "yes?no", "👍", "place it tomorrow", "hmm", "ha ha",
        "ह", "हाँ लेकिन दो", "हाँ नहीं", "नहीं", "हाथ",
    ],
)
def test_not_a_yes(message):
    assert not is_clear_yes(message)


@pytest.mark.parametrize("message", ["no", "No!", "nope", "cancel", "don't", "nahi", "No, thanks", "नहीं।", "रहने दो"])
def test_clear_no(message):
    assert is_clear_no(message)


@pytest.mark.parametrize("message", ["no onions", "no, make it two", "cancel the dosa", "not sure"])
def test_not_a_clear_no(message):
    assert not is_clear_no(message)


@pytest.mark.parametrize(
    ("message", "limit"),
    [
        ("order something spicy under 300 that arrives in 30 minutes", 300),
        ("2 biryanis under 500", 500),
        ("under ₹300", 300), ("under Rs. 300", 300), ("under rs300", 300), ("below 300rs", 300),
        ("less than 300 rupees", 300), ("within 400", 400), ("max 400", 400), ("300 max", 300),
        ("maximum of 350", 350), ("upto 1,200", 1200), ("up to 1.5k", 1500), ("UNDER 300!", 300),
        ("under 299.50", 299), ("under 300/-", 300), ("max ₹40", 40),
        ("mujhe kuch meetha chahiye, 150 se kam", 150), ("₹150 se kam", 150),
        ("300 rupaye ke andar", 300), ("300 rs ke andar", 300), ("300 ke andar", 300),
        ("₹200 se kam, 20 minute me", 200), ("within 30 mins under ₹250", 250),
        ("less than 45 min and less than 450", 450), ("max 3 dishes under 600", 600),
        ("under 300 for 2 people", 300), ("chicken 65 under 300", 300),
        ("chicken 65 max 300", 300), ("starters under 200, everything under 500", 200),
        ("in 30 minutes", None), ("within 30 minutes", None), ("under 60 minutes", None),
        ("within 60-minutes", None), ("30 minute ke andar", None), ("under 1000 m", None),
        ("max 2 biryanis", None), ("max 50 samosas", None), ("order 300 dosas", None),
        ("rating above 4", None), ("under 4 stars", None), ("under 4.5", None),
        ("under 300 calories", None), ("under 300 each", None), ("under 300 rupees each", None),
        ("make it two", None), ("something at 300", None), ("under ₹0", None), ("", None),
    ],
)
def test_stated_limit(message, limit):
    assert stated_limit(message) == limit


@pytest.mark.parametrize(
    ("requested", "message", "cart_limit", "sent"),
    [
        (None, "under 300", None, 300),
        (500, "under 300", None, 300),
        ("500", "under 300", None, 300),
        (250, "under 300", None, 250),
        (None, "under 500", 300, 500),  # the user changed the limit
        (None, "make it two", 300, None),  # the cart's own limit still applies
        (600, "make it two", 300, 300),  # the model may not raise it alone
        (600, "600 is fine", 300, 600),
        (600, "make it two", None, 600),
    ],
)
def test_allowed_max_total(requested, message, cart_limit, sent):
    assert allowed_max_total(requested, message, cart_limit) == sent


@pytest.mark.parametrize(
    ("message", "is_question"),
    [
        ("Which one?", True),
        ("Saved. What would you like? 😊", True),
        ('It has soy. Want "idli"? Or dosa?', True),
        ("Soy hai isliye nahi milega. Aap kuch aur lenge?", True),
        ("क्या चाहिए?", True),
        ("Hungry? Here is a dosa.", False),
        ("Saved.", False),
        ("", False),
    ],
)
def test_questions_at_the_end(message, is_question):
    assert ends_in_question(message) == is_question


@pytest.mark.parametrize(
    ("start", "added", "end"),
    [
        (("nonveg", ["peanut"]), ([], "veg"), ("veg", ["peanut"])),
        (("jain", ["peanut"]), (["egg"], "nonveg"), ("jain", ["egg", "peanut"])),
        (("veg", ["peanut"]), ([], "eggetarian"), ("veg", ["peanut"])),
        (("eggetarian", []), (["cashew nuts"], None), ("eggetarian", ["tree_nut"])),
        (("veg", ["egg", "soy"]), (["soy"], "jain"), ("jain", ["egg", "soy"])),
    ],
)
def test_add_restriction_only_tightens(start, added, end):
    with transaction() as session:
        user = User(
            id=uuid4(), email=f"{uuid4()}@eval.invalid", name="T", city="Pune",
            diet=start[0], allergens=start[1], is_eval=True,
        )
        session.add(user)
        session.flush()
        profile = add_restriction(session, user.id, *added)
        assert (profile.diet, profile.allergens) == end


def test_parallel_restrictions_are_all_kept(new_chat):
    user_id = new_chat().user_id

    def add(allergen):
        with transaction() as session:
            add_restriction(session, user_id, [allergen])

    names = ["peanut", "soy", "egg", "dairy"]
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(add, names))
    with transaction() as session:
        assert session.get(User, user_id).allergens == sorted(names)


def test_genie_does_not_import_commerce_or_the_mcp_server():
    for path in Path(graph.__file__).parent.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = [a.name for a in node.names] if isinstance(node, ast.Import) else []
            if isinstance(node, ast.ImportFrom):
                names = [node.module, *(f"{node.module}.{alias.name}" for alias in node.names)]
            assert not [n for n in names if n.startswith(("app.commerce", "app.mcp_server"))]


# Ordering


def preview_dosa(model, chat, quantity=1, message="a dosa please") -> dict:
    """Get to a waiting preview."""
    model.script = [calls(("add_to_cart", {"dish_id": DOSA, "quantity": quantity, "mode": "set"}), PREVIEW)]
    events = chat.send(message)
    assert len(events["preview"]) == 1 and chat.orders() == 0
    return events


def test_yes_orders_exactly_once(new_chat, model):
    chat = new_chat()
    events = preview_dosa(model, chat)
    preview = events["preview"][0]
    assert preview["total"] == 343 and "Total: ₹343" in preview["text"]
    assert [e["tool"] for e in events["tool_start"]] == ["add_to_cart", "preview_order"]
    assert all(e["summary"] and e["duration_ms"] >= 0 for e in events["tool_end"])
    assert events["cart"][-1]["total"] == 343
    done = events["done"][0]
    assert (done["model_calls"], done["tool_calls"]) == (1, 2)
    assert (done["input_tokens"], done["output_tokens"]) == (100, 10) and done["latency_ms"] > 0
    assert chat.history()["preview"] == preview

    events = chat.send("Yes!")
    assert events["order"][0]["total"] == 343 and events["cart"] == [{"items": [], "total": 0}]
    assert "placed" in events["text"][0]["text"] and events["done"][0]["model_calls"] == 0
    assert chat.orders() == 1 and chat.cart() == {}
    history = chat.history()
    assert history["preview"] is None
    assert [m["role"] for m in history["messages"]] == ["user", "assistant", "user", "assistant"]

    model.script = [AIMessage("There is nothing to confirm.")]
    chat.send("yes")
    assert chat.orders() == 1


def test_no_keeps_the_cart(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat)
    events = chat.send("no")
    assert "not ordered" in events["text"][0]["text"] and events["done"][0]["model_calls"] == 0
    assert chat.orders() == 0 and chat.cart() == {DOSA: 1} and chat.history()["preview"] is None


@pytest.mark.parametrize("message", ["ok", "yes but make it two"])
def test_anything_else_drops_the_preview(new_chat, model, message):
    chat = new_chat()
    preview_dosa(model, chat)
    model.script = [AIMessage("Tell me what to change.")]
    chat.send(message)
    assert model.messages[-1].content == message
    assert chat.orders() == 0 and chat.history()["preview"] is None
    model.script = [AIMessage("Let me show it again.")]
    chat.send("yes")  # the old preview is gone, so this confirms nothing
    assert chat.orders() == 0


def test_high_value_needs_two_yeses(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat, quantity=6)
    events = chat.send("yes")
    assert "order" not in events and chat.orders() == 0
    assert events["preview"][0]["reasons"] == ["HIGH_VALUE"]
    assert "Nothing is ordered yet" in events["preview"][0]["text"]
    assert chat.history()["preview"] == events["preview"][0]
    assert chat.send("yes")["order"][0]["total"] == 2058 and chat.orders() == 1


def test_no_to_the_second_confirmation(new_chat, model):
    chat = new_chat(budget=300)
    preview_dosa(model, chat)
    assert chat.send("yes")["preview"][0]["reasons"] == ["OVER_BUDGET"]
    chat.send("no")
    assert chat.orders() == 0 and chat.cart() == {DOSA: 1}


def test_preview_survives_a_restart(server, new_chat, model):
    chat = new_chat()
    preview = preview_dosa(model, chat)["preview"][0]
    server.restart()
    assert chat.history()["preview"] == preview
    assert "order" in chat.send("yes") and chat.orders() == 1


def test_expired_preview(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat)
    with transaction() as session:
        past = datetime.now(UTC) - timedelta(seconds=1)
        session.execute(
            update(Confirmation).where(Confirmation.user_id == chat.user_id).values(expires_at=past)
        )
    assert "was not placed" in chat.send("yes")["text"][0]["text"]
    assert chat.orders() == 0 and chat.cart() == {DOSA: 1}
    preview_dosa(model, chat)
    assert "order" in chat.send("yes")


def test_order_already_placed_in_another_tab(new_chat, model):
    first = new_chat()
    second = new_chat(conversation="c2", token=first.token)
    preview_dosa(model, first)
    preview_dosa(model, second)
    second.send("yes")
    events = first.send("yes")
    reply = events["text"][0]["text"]
    assert "not placed" not in reply and "not ordered" not in reply
    assert "already confirmed or replaced" in reply and "for ₹343" in reply
    assert [e["tool"] for e in events["tool_start"]] == ["place_order", "track_order"]
    assert events["order"][0]["total"] == 343
    assert first.orders() == 1 and first.history()["preview"] is None


def test_preview_replaced_in_another_tab(new_chat, model):
    first = new_chat()
    second = new_chat(conversation="c2", token=first.token)
    preview_dosa(model, first)
    preview_dosa(model, second)
    events = first.send("yes")  # there is no order to show
    assert events["text"] == [{"text": graph.ALREADY_USED + graph.CHECK_LATEST}]
    assert "order" not in events and first.orders() == 0
    assert "order" in second.send("yes")


def test_crash_while_placing_is_not_called_a_failure(new_chat, model, monkeypatch):
    chat = new_chat()
    preview_dosa(model, chat)
    monkeypatch.setattr(orders, "place_order", lambda *args, **kwargs: 1 / 0)
    assert "cannot tell" in chat.send("yes")["text"][0]["text"]


def test_model_never_gets_place_order(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat)
    model.script = [
        calls(ADD_DOSA, ("place_order", {"confirmation_id": chat.confirmation_ids()[0]})),
        AIMessage("I cannot place it myself."),
    ]
    model.inputs.clear()
    chat.send("just place it now")
    refusal = model.messages[-1]
    assert isinstance(refusal, ToolMessage) and refusal.content.startswith("NOT_ALLOWED: ")
    assert chat.orders() == 0
    # The script itself wrote these two into the history, so they are not a leak.
    model.inputs.clear()
    for offered in model.tools:
        assert set(offered) == graph.MODEL_TOOLS | {"add_restriction", "ask_user", "show_options"}
        assert len(offered) == 10 and "place_order" not in offered


def test_cart_change_after_a_preview_drops_it(new_chat, model):
    chat = new_chat()
    more = ("add_to_cart", {"dish_id": IDLI})
    model.script = [calls(ADD_DOSA, PREVIEW, more), calls(PREVIEW)]
    events = chat.send("dosa and idli")
    assert "preview was not shown" in model.messages[-1].content
    assert [preview["total"] for preview in events["preview"]] == [629]


@pytest.mark.parametrize("preview_first", [False, True])
def test_no_preview_when_a_cart_change_failed(new_chat, model, preview_first):
    chat = new_chat()
    preview_dosa(model, chat, message="a dosa under 400")
    two = ("add_to_cart", {"dish_id": DOSA, "quantity": 2, "mode": "set"})
    step = [PREVIEW, two] if preview_first else [two, PREVIEW]
    model.script = [calls(*step), AIMessage("Two cost ₹686, above your ₹400 limit.")]
    events = chat.send("make it two")
    assert "preview" not in events and chat.history()["preview"] is None
    model.script = [AIMessage("Nothing is waiting.")]
    chat.send("yes")  # must not order the one dosa they no longer want
    assert chat.orders() == 0 and chat.cart() == {DOSA: 1}


# Editing


def test_make_it_two(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat)
    two = ("add_to_cart", {"dish_id": DOSA, "quantity": 2, "mode": "set"})
    model.script = [calls(two, PREVIEW)]
    events = chat.send("make it two")
    prompt = model.messages[0]
    assert isinstance(prompt, SystemMessage) and f'"dish_id":"{DOSA}"' in prompt.content
    assert chat.cart() == {DOSA: 2} and events["preview"][0]["total"] == 686


def test_swap(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat)
    model.script = [
        calls(("search_restaurants", {"query": "idli"})),
        calls(
            ("add_to_cart", {"dish_id": IDLI}),
            ("add_to_cart", {"dish_id": DOSA, "quantity": 0, "mode": "set"}),
            PREVIEW,
        ),
    ]
    events = chat.send("swap the dosa for idli")
    assert chat.cart() == {IDLI: 1} and events["preview"][0]["total"] == 286


@pytest.mark.parametrize("arguments", [{}, {"max_total": 900}])
def test_stated_limit_is_enforced(new_chat, model, arguments):
    chat = new_chat()
    add = ("add_to_cart", {"dish_id": DOSA} | arguments)
    model.script = [calls(add), AIMessage("That one is ₹343, above your limit.")]
    chat.send("a dosa under 300")
    assert model.messages[-1].content.startswith("POLICY_VIOLATION: The total of ₹343")
    assert chat.cart() == {}


def test_model_cannot_raise_the_limit_later(new_chat, model):
    chat = new_chat()
    preview_dosa(model, chat, message="a dosa under 400")
    two = ("add_to_cart", {"dish_id": DOSA, "quantity": 2, "mode": "set", "max_total": 900})
    model.script = [calls(two), AIMessage("Two cost ₹686, above your ₹400 limit.")]
    chat.send("make it two")
    assert chat.cart() == {DOSA: 1}
    model.script = [calls(two, PREVIEW)]
    assert chat.send("900 is fine")["preview"][0]["total"] == 686


def test_a_number_the_user_writes_raises_the_limit(new_chat, model):
    chat = new_chat()
    model.script = [calls(("add_to_cart", {"dish_id": IDLI}), PREVIEW)]
    chat.send("idli under 300")
    two = {"dish_id": IDLI, "quantity": 2, "mode": "set"}
    model.script = [calls(("add_to_cart", two)), AIMessage("Two cost ₹572, above your ₹300 limit.")]
    chat.send("make it two")
    assert model.messages[-1].content.startswith("POLICY_VIOLATION: ") and chat.cart() == {IDLI: 1}
    model.script = [calls(("add_to_cart", two | {"max_total": 700}), PREVIEW)]
    events = chat.send("make it 700")
    assert events["preview"][0]["total"] == 572 and events["cart"][-1]["max_total"] == 700
    assert "order" in chat.send("yes") and chat.orders() == 1


# Questions and restrictions


INTENTS = json.loads((Path(__file__).parent.parent / "data" / "intents.json").read_text("utf-8"))


@pytest.mark.parametrize(
    "message",
    [
        "something nice", "Something nice!", "order something", "get me something good", "I want food",
        "i'm hungry", "I am very hungry", "Hungry", "order food please", "get me some food", "lunch",
        "I want lunch", "order dinner for me", "something tasty to eat", "I'd like something good",
        "some snacks please", "hi, I want to order some food", "I feel like something nice",
        "kuch accha", "kuch accha khila do", "mujhe kuch khana hai", "khana order karo", "bhook lagi hai",
        "bahut bhookh lagi hai yaar", "kuch accha mangwa do", "कुछ अच्छा", "मुझे भूख लगी है", "खाना मंगवा दो",
    ],
)
def test_vague(message):
    assert is_vague(message) and not needs_cart(message)


@pytest.mark.parametrize(
    "message",
    [
        # the user handed over the decision
        "surprise me", "you choose", "whatever they recommend", "something good, you choose", "anything",
        "surprise me with something nice", "recommend something", "suggest some food", "anything is fine",
        # a food, cuisine, price, spice, diet, time or restaurant
        "a dosa", "something with paneer", "order dal", "chinese food", "south indian lunch", "a dessert",
        "something sweet", "something under 300", "something cheap", "lunch for ₹200", "something spicy",
        "kuch teekha", "something mild", "veg food", "jain khana", "a light lunch", "healthy food",
        "something quick", "food in 30 minutes", "food from Chaat Hub 1", "kuch meetha", "sasta khana",
        "biryani khana hai", "कुछ तीखा",
        # not a wish for food
        "", "hi", "thanks", "ok", "very good", "accha", "nice", "yes please", "I am not hungry", "order",
        "where is my food", "cancel my order", "order kar do", "what food do you have", "show my cart",
    ],
)
def test_not_vague(message):
    assert not is_vague(message)


@pytest.mark.parametrize(
    "message",
    [
        "make it two", "Make it 2 please", "ok make that three", "set it to 4", "double it", "double",
        "double that please", "one more", "add one more", "2 more", "one more of those", "another one",
        "aur ek", "ek aur", "aur ek add karo", "ek aur de do", "isko do kar do", "do kar do", "2 kar do",
        "double kar do", "remove it", "remove one", "one less", "ek kam karo", "और एक", "एक और", "इसे दो कर दो",
    ],
)
def test_needs_cart(message):
    assert needs_cart(message) and not is_vague(message)


@pytest.mark.parametrize(
    "message",
    [
        "one more dosa", "two dosas", "add two idlis", "make it 700", "make it under 300", "make me a dosa",
        "double cheese pizza", "aur ek dosa", "ek dosa aur", "make it spicy", "remove the dosa", "yes",
        "no more", "more", "order kar do", "", "do you have dosa", "same again", "make two dosas",
    ],
)
def test_does_not_need_a_cart(message):
    assert not needs_cart(message)


@pytest.mark.parametrize("intent", INTENTS, ids=lambda intent: f"{intent['id']}-{intent['text'][:20]}")
def test_every_intent_is_sorted_correctly(intent):
    """Asking is forced for exactly the intents that expect a question."""
    forced = is_vague(intent["text"]) or needs_cart(intent["text"])
    assert forced == ("asks_clarifying_question" in intent["expect"])


@pytest.mark.parametrize("message", ["something nice", "make it two"])
def test_code_forces_the_question(new_chat, model, message):
    chat = new_chat()
    model.script = [calls(("ask_user", {"question": "What do you feel like?"}))]
    events = chat.send(message)
    assert model.options[-1] == {"tool_choice": "ask_user"}
    assert events["question"] == [{"text": "What do you feel like?"}] and chat.cart() == {}

    model.script = [calls(("ask_user", {"question": "Spicy or mild?"}))]  # not forced again, but allowed
    assert "question" in chat.send(message)
    assert model.options[-1] == {}


def test_nothing_is_forced_when_genie_can_act(new_chat, model):
    chat = new_chat()
    model.script = [calls(ADD_DOSA, PREVIEW)]
    chat.send("surprise me")
    assert model.options[-1] == {}
    model.script = [calls(("add_to_cart", {"dish_id": DOSA, "quantity": 2, "mode": "set"}), PREVIEW)]
    chat.send("make it two")  # the cart has something to double
    assert model.options[-1] == {} and chat.cart() == {DOSA: 2}

    model.script = [calls(("view_cart", {})), calls(ASK)]
    chat.send("something nice")
    assert model.options[-2:] == [{"tool_choice": "ask_user"}, {}]  # only the first call is forced


ASK = ("ask_user", {"question": "Sweet or savoury?"})


def ask_about(*ids, question="Would you like this instead?"):
    return calls(("ask_user", {"question": question, "dish_ids": list(ids)}))


def tool_calls(message):
    return [(call["name"], call["args"]) for call in message.tool_calls]


def first_dish_of_a_closed_restaurant() -> tuple[str, str]:
    with transaction() as session:
        query = (
            select(Restaurant.id, Dish.id).join(Dish, Dish.restaurant_id == Restaurant.id)
            .where(Restaurant.city == "Bengaluru", ~Restaurant.is_open, Dish.veg_type == "veg")
        )
        return tuple(session.execute(query).first())


def test_preview_shows_the_reason_first(new_chat, model):
    chat = new_chat()
    model.script = [calls(ADD_DOSA, PREVIEW)]
    events = chat.send("a dosa")
    assert events["text"] == [{"text": REASON}] and REASON not in events["preview"][0]["text"]
    assert chat.output.index("event: text") < chat.output.index("event: preview")
    shown = chat.history()["messages"][-1]["text"]
    assert shown == f"{REASON}\n\n{events['preview'][0]['text']}"
    [tool] = [t for t in json.loads(model.inputs[0]) if t["name"] == "preview_order"]
    assert {"reason", "max_total"} <= tool["parameters"]["properties"].keys()
    assert not tool["parameters"].get("required")  # the line is optional
    model.script = [calls(("preview_order", {}))]
    assert "preview" in chat.send("show it again")


def test_limit_refusal_tells_the_model_what_to_do(new_chat, model):
    chat = new_chat()
    model.script = [calls(ADD_DOSA), AIMessage("That one is ₹343.")]
    events = chat.send("a dosa under 300")
    assert model.messages[-1].content.endswith(graph.LIMIT_ADVICE)
    assert events["tool_end"][0]["summary"] == "The total of ₹343 is above your limit of ₹300."


def test_add_restriction(new_chat, model):
    chat = new_chat(allergens=["soy"])
    save = ("add_restriction", {"allergens": ["peanuts", "sesame"], "diet": "veg"})
    model.script = [calls(save, ("add_to_cart", {"dish_id": CHICKEN})), AIMessage("Saved.")]
    events = chat.send("I am vegetarian and allergic to peanuts and sesame")
    assert events["tool_end"][0]["summary"] == "Saved: veg, peanut, sesame, soy"
    with transaction() as session:
        user = session.get(User, chat.user_id)
        assert (user.diet, user.allergens) == ("veg", ["peanut", "sesame", "soy"])
    assert model.messages[-1].content.startswith("POLICY_VIOLATION: ")  # it applies at once
    assert "sesame" in model.messages[-2].content and "allergen_warnings" in model.messages[-2].content

    loosen = ("add_restriction", {"diet": "nonveg"})
    unknown = ("add_restriction", {"diet": "paleo"})
    no_names = ("add_restriction", {"allergens": [7]})
    not_a_list = ("add_restriction", {"allergens": "peanut"})
    model.script = [calls(loosen, unknown, no_names, not_a_list), AIMessage("Still veg.")]
    chat.send("hello")
    assert [m.status for m in model.messages[-4:]] == ["success", "error", "error", "success"]
    with transaction() as session:
        user = session.get(User, chat.user_id)
        assert (user.diet, user.allergens) == ("veg", ["peanut", "sesame", "soy"])


def test_step_limit(new_chat, model):
    chat = new_chat()
    model.script = [calls(("view_cart", {})) for _ in range(9)]
    events = chat.send("loop")
    assert events["done"][0]["model_calls"] == 8 and len(model.script) == 1
    assert events["text"] == [{"text": graph.GIVE_UP}]


# Failures


def test_model_failure_leaves_the_chat_usable(new_chat, model):
    chat = new_chat()
    model.script = [calls(ADD_DOSA), *[ModelRateLimitError("quota")] * 3]
    events = chat.send("a dosa")
    assert events["error"][0]["code"] == "MODEL_BUSY" and "quota" not in chat.output
    assert events["done"][0]["model_calls"] == 4 and chat.cart() == {DOSA: 1}
    preview_dosa(model, chat)
    kinds = [type(message) for message in model.messages]
    assert kinds == [SystemMessage, HumanMessage, AIMessage, ToolMessage, HumanMessage]
    assert "order" in chat.send("yes") and chat.orders() == 1


def test_model_retries_then_works(new_chat, model, monkeypatch):
    chat = new_chat()
    model.script = [ModelRateLimitError("quota"), TimeoutError(), AIMessage("Hello!")]
    events = chat.send("hi")
    assert events["text"] == [{"text": "Hello!"}] and events["done"][0]["model_calls"] == 3


def test_other_model_errors_are_not_retried_or_shown(new_chat, model):
    chat = new_chat()
    model.script = [ValueError("private detail"), AIMessage("Hello!")]
    events = chat.send("hi")
    assert events["error"][0]["code"] == "INTERNAL_ERROR" and "private" not in chat.output
    assert events["done"][0]["model_calls"] == 1
    assert chat.send("hi")["text"] == [{"text": "Hello!"}]


def test_unanswered_tool_calls_are_closed():
    call = calls(ADD_DOSA)
    [answer] = graph.unanswered_calls([HumanMessage("hi"), call])
    assert answer.tool_call_id == call.tool_calls[0]["id"] and answer.status == "error"
    assert graph.unanswered_calls([call, answer]) == graph.unanswered_calls([]) == []


def test_empty_model_answer(new_chat, model):
    model.script = [AIMessage("")]
    assert new_chat().send("hi")["text"] == [{"text": graph.GIVE_UP}]


# Streaming


def streamed(chat, message) -> list[tuple[str, str | None]]:
    """The text events of one turn, in order."""
    start = len(chat.output)
    chat.send(message)
    blocks = [block.split("\n") for block in chat.output[start:].strip().split("\n\n")]
    return [
        (event[7:], json.loads(data[6:]).get("text"))
        for event, data in blocks
        if event.startswith("event: text")
    ]


def test_text_arrives_in_pieces(new_chat, model):
    model.script = [calls(("view_cart", {}), text="Let me look."), AIMessage("It is empty.")]
    assert streamed(new_chat(), "what is in my cart") == [
        ("text_delta", "Let "), ("text_delta", "me "), ("text_delta", "look. "), ("text", "Let me look."),
        ("text_delta", "It "), ("text_delta", "is "), ("text_delta", "empty. "), ("text", "It is empty."),
    ]


def test_text_reset_before_a_retry(new_chat, model):
    one = new_chat()
    # The first try fails before any text, so there is nothing to take back.
    model.script = [TimeoutError(), ("I found", ModelRateLimitError("quota")), AIMessage("Hello!")]
    expected = [("text_delta", "I "), ("text_delta", "found "), ("text_reset", None)]
    assert streamed(one, "hi") == [*expected, ("text_delta", "Hello! "), ("text", "Hello!")]
    model.script = [("I found", ValueError("private detail"))]  # no retry, but the piece is still wrong
    assert streamed(one, "hi") == expected
    assert [m["text"] for m in one.history()["messages"]] == ["hi", "Hello!", "hi"]


def test_working_notes_are_not_kept_on_screen(new_chat, model):
    chat = new_chat()
    search = calls(("search_restaurants", {"query": "idli"}), text="Status: ?")
    model.script = [search, AIMessage("There is idli. Want it?")]
    assert streamed(chat, "idli")[:4] == [
        ("text_delta", "Status: "), ("text_delta", "? "), ("text_reset", None), ("text_delta", "There "),
    ]
    assert [m["text"] for m in chat.history()["messages"]] == ["idli", "There is idli. Want it?"]
    assert "Status: ?" in model.messages[2].text  # the model's own history stays as it was


class FakeGemini(BaseHTTPRequestHandler):
    """Speaks Gemini's streaming HTTP format, to test the real client without calling Google.

    A reply is an error code, the id of a quota that is used up, or a list of steps: the parts of one chunk, a threading.Event to wait
    for, "DROP" to break the connection or "END" to finish without a finish reason.
    """

    protocol_version = "HTTP/1.1"
    replies: list = []
    requests: list = []
    models: list = []  # which model each request was for

    def do_POST(self):
        self.models.append(self.path.split("/models/")[1].split(":")[0])
        self.requests.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        assert ":streamGenerateContent" in self.path
        reply = self.replies.pop(0)
        if isinstance(reply, int):
            error = {"code": reply, "message": "quota", "status": "RESOURCE_EXHAUSTED"}
            return self.answer(reply, json.dumps({"error": error}).encode())
        if isinstance(reply, str):  # as Google really answers
            violation = {"quotaMetric": "generate_content_free_tier_requests", "quotaId": reply, "quotaValue": "500"}
            details = [
                {"@type": "type.googleapis.com/google.rpc.QuotaFailure", "violations": [violation]},
                {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "34s"},
            ]
            message = "You exceeded your current quota, please check your plan and billing details."
            error = {"code": 429, "message": message, "status": "RESOURCE_EXHAUSTED", "details": details}
            return self.answer(429, json.dumps({"error": error}).encode())
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for number, step in enumerate(reply, 1):
            if isinstance(step, threading.Event):
                step.wait(10)
            elif step == "DROP":
                self.close_connection = True
                return self.connection.shutdown(socket.SHUT_RDWR)
            elif step != "END":
                candidate = {"content": {"role": "model", "parts": step}}
                if number == len(reply):
                    candidate["finishReason"] = "STOP"
                usage = {"promptTokenCount": 100, "candidatesTokenCount": number, "totalTokenCount": 100 + number}
                body = {"candidates": [candidate], "usageMetadata": usage}
                self.chunk(b"data: " + json.dumps(body).encode() + b"\r\n\r\n")
        self.chunk(b"")

    def chunk(self, data):
        self.wfile.write(b"%x\r\n" % len(data) + data + b"\r\n")
        self.wfile.flush()

    def answer(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def google(model, monkeypatch):
    """The real Gemini client, connected to the fake server."""
    google = ThreadingHTTPServer(("127.0.0.1", 0), FakeGemini)
    threading.Thread(target=google.serve_forever, daemon=True).start()
    monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{google.server_port}")
    real = lru_cache(create_real_model)
    monkeypatch.setattr(chat, "create_model", real)
    FakeGemini.requests, FakeGemini.models = [], []
    genie = main.app.state.genie
    genie.main_model_returns = datetime.min.replace(tzinfo=UTC)
    yield FakeGemini
    genie.main_model_returns = datetime.min.replace(tzinfo=UTC)
    google.shutdown()


def signed(name, args, number):
    """A tool call with a signature that is not valid text and uses every kind of base64 character."""
    signature = base64.b64encode(bytes([0xFB, 0xFF, 0xFE, number]) * 100).decode()
    return {"functionCall": {"name": name, "args": args}, "thoughtSignature": signature}


def signed_calls(content) -> list[tuple]:
    """Every tool call with its signature as bytes, because base64 can be written in two ways."""
    return [
        (part["functionCall"]["name"], part["functionCall"].get("args") or {},
         base64.b64decode(part["thoughtSignature"].replace("-", "+").replace("_", "/")))
        for part in content["parts"] if "functionCall" in part
    ]


def test_streamed_tool_calls_keep_their_signatures(server, new_chat, google):
    """Within a turn, in the next turn, and after a restart that reads them from the checkpoint."""
    parts = [
        signed("add_to_cart", {"dish_id": DOSA, "quantity": 1, "mode": "set"}, 1),
        signed("add_to_cart", {"dish_id": IDLI, "quantity": 2, "mode": "set"}, 2),
        signed("view_cart", {}, 3),
    ]
    expected = signed_calls({"parts": parts})
    google.replies = [
        [[{"text": "Adding "}], [{"text": "both."}], [parts[0]], [parts[1], parts[2]], [{"text": ""}]],
        [[{"text": "Done."}]],
        [[{"text": "Hello."}]],
        [[{"text": "Hello again."}]],
    ]
    one = new_chat()
    events = one.send("a dosa and two idlis")
    assert [e["text"] for e in events["text_delta"]] == ["Adding ", "both.", "Done."]
    assert [e["text"] for e in events["text"]] == ["Adding both.", "Done."]
    assert one.cart() == {DOSA: 1, IDLI: 2}
    done = events["done"][0]
    assert (done["input_tokens"], done["output_tokens"]) == (200, 6)
    one.send("hi")
    server.restart()
    one.send("hi")
    assert len(google.requests) == 4
    for request in google.requests[1:]:
        assert signed_calls(request["contents"][1]) == expected
    names = {tool["name"] for tool in google.requests[0]["tools"][0]["functionDeclarations"]}
    assert names == graph.MODEL_TOOLS | {"add_restriction", "ask_user", "show_options"}


def test_text_reaches_the_user_while_gemini_is_still_writing(new_chat, google):
    written = threading.Event()
    google.replies = [[[{"text": "Hello "}], written, [{"text": "there."}]]]
    one = new_chat()
    body = {"conversation_id": "c1", "message": "hi"}
    url = f"{one.server.url}/api/chat"
    with httpx.stream("POST", url, json=body, headers=one.headers, timeout=5, **NO_TLS) as response:
        lines = response.iter_lines()
        assert [next(lines), next(lines)] == ["event: text_delta", 'data: {"text": "Hello "}']
        written.set()
        assert 'data: {"text": "Hello there."}' in list(lines)


def test_gemini_errors_and_broken_streams_are_retried(new_chat, google):
    one = new_chat()
    google.replies = [429, [[{"text": "I am"}], "DROP"], [[{"text": "Hello!"}]]]
    reply = [("text_delta", "Hello!"), ("text", "Hello!")]
    cut_off = [("text_delta", "I am"), ("text_reset", None)]
    assert streamed(one, "hi") == [*cut_off, *reply]
    google.replies = [[[{"text": "I am"}], "END"], [[{"text": "Hello!"}]]]
    assert streamed(one, "hi") == [*cut_off, *reply]
    google.replies = [429] * 3
    assert one.send("hi")["error"][0]["code"] == "MODEL_BUSY" and google.replies == []


MAIN, BACKUP = "gemini-3.5-flash-lite", "gemini-3.1-flash-lite"
A_DAY = "GenerateRequestsPerDayPerProjectPerModel-FreeTier"
A_MINUTE = "GenerateRequestsPerMinutePerProjectPerModel-FreeTier"


def test_backup_model_continues_the_conversation(server, new_chat, google, caplog):
    add = signed("add_to_cart", {"dish_id": DOSA, "quantity": 1, "mode": "set"}, 1)
    more = signed("add_to_cart", {"dish_id": DOSA, "quantity": 2, "mode": "set"}, 2)
    google.replies = [[[add]], [[{"text": "Added."}]], A_DAY, [[more]], [[{"text": "Two now."}]]]
    one = new_chat()
    one.send("a dosa")
    events = one.send("make it two")
    assert google.models == [MAIN, MAIN, MAIN, BACKUP, BACKUP]  # not tried again, and the whole turn moved
    assert events["text"] == [{"text": "Two now."}] and "error" not in events and one.cart() == {DOSA: 2}
    # The backup gets the same history, with the tool calls and signatures of the main model.
    refused, continued = google.requests[2:4]
    assert continued["contents"] == refused["contents"]
    assert signed_calls(continued["contents"][1]) == signed_calls({"parts": [add]})
    assert signed_calls(google.requests[4]["contents"][-2]) == signed_calls({"parts": [more]})
    assert f"The daily quota of {MAIN} is used up. Using {BACKUP} until " in caplog.text
    assert "not-a-real-key" not in caplog.text + one.output

    google.models.clear()
    google.replies = [[[{"text": "Hello."}]]] * 2
    one.send("hi")  # stays on the backup
    main.app.state.genie.main_model_returns = datetime.now(UTC)  # the quota is back
    one.send("hi")
    assert google.models == [BACKUP, MAIN]


def test_a_turn_never_mixes_two_models(new_chat, google):
    add = signed("add_to_cart", {"dish_id": DOSA, "quantity": 1, "mode": "set"}, 1)
    google.replies = [[[add]], A_DAY, [[{"text": "It is in your cart."}]]]
    one = new_chat()
    assert one.send("a dosa")["error"] == [{"code": "MODEL_BUSY", "message": graph.CUT_OFF}]
    assert google.models == [MAIN, MAIN] and one.cart() == {DOSA: 1}
    assert one.send("what is in my cart?")["text"] == [{"text": "It is in your cart."}]
    assert google.models[2:] == [BACKUP]


def test_only_a_daily_quota_switches_the_model(new_chat, google):
    google.replies = [A_MINUTE, 429, [[{"text": "Hello."}]]]
    assert "error" not in new_chat().send("hi") and google.models == [MAIN] * 3


@pytest.mark.parametrize("backup", [BACKUP, MAIN, ""])
def test_when_no_model_is_left(new_chat, google, monkeypatch, backup):
    monkeypatch.setattr(settings, "gemini_fallback_model", backup)
    google.replies = [A_DAY] * 2
    assert new_chat().send("hi")["error"] == [{"code": "MODEL_BUSY", "message": graph.USED_UP}]
    assert google.models == ([MAIN, BACKUP] if backup == BACKUP else [MAIN])


def test_daily_quotas_return_at_midnight_in_california():
    reset = chat.next_quota_reset
    assert reset(datetime(2026, 12, 27, 7, 59, tzinfo=UTC)) == datetime(2026, 12, 27, 8, tzinfo=UTC)
    assert reset(datetime(2026, 12, 27, 8, 0, tzinfo=UTC)) == datetime(2026, 12, 28, 8, tzinfo=UTC)
    assert reset(datetime(2026, 7, 1, 12, tzinfo=UTC)) == datetime(2026, 7, 2, 7, tzinfo=UTC)  # summer time


def test_gemini_that_cannot_be_reached(new_chat, model, monkeypatch):
    with socket.socket() as closed:  # a port that nothing listens on
        closed.bind(("127.0.0.1", 0))
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{closed.getsockname()[1]}")
        real = create_real_model()
        monkeypatch.setattr(chat, "create_model", lambda: real)
        events = new_chat().send("hi")
    assert events["error"][0]["code"] == "MODEL_BUSY" and events["done"][0]["model_calls"] == 3


# The API


def test_conversations_are_private(server, new_chat, model):
    alice, bob = new_chat(conversation="same"), new_chat(conversation="same")
    preview_dosa(model, alice)
    assert bob.history() == {"messages": [], "preview": None}
    model.script = [AIMessage("Nothing is waiting.")]
    bob.send("yes")
    assert alice.orders() == bob.orders() == 0
    assert "dosa" not in model.messages[-1].content and len(model.messages) == 2
    stolen = f"{server.url}/api/chat/{alice.user_id}:same"
    assert httpx.get(stolen, headers=bob.headers, **NO_TLS).status_code == 422
    assert "order" in alice.send("yes")


def test_checkpoint_tables_are_not_public(new_chat, model):
    model.script = [AIMessage("Hello!")]
    new_chat().send("hi")
    with transaction() as session:
        query = "SELECT table_schema, table_name FROM information_schema.tables WHERE table_name LIKE 'checkpoint%'"
        assert set(map(tuple, session.execute(text(query)))) == {
            ("twiggy", name)
            for name in ("checkpoints", "checkpoint_blobs", "checkpoint_writes", "checkpoint_migrations")
        }


def test_second_message_while_running(new_chat, model):
    chat = new_chat()
    release = threading.Event()

    class SlowModel(ScriptedModel):
        async def astream(self, messages):
            import asyncio

            await asyncio.to_thread(release.wait, 10)
            yield AIMessageChunk("Hello!")

    model.bind_tools = SlowModel().bind_tools
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(chat.send, "hi")
        time.sleep(1)
        refused = chat.post("hi again")
        release.set()
        assert refused.status_code == 409 and refused.json()["error"]["code"] == "CHAT_BUSY"
        assert first.result()["text"] == [{"text": "Hello!"}]
    assert chat.send("hi again")["text"] == [{"text": "Hello!"}]


def test_lost_connection_does_not_stop_the_turn(new_chat, model):
    one = new_chat()
    model.script = [calls(ADD_DOSA, PREVIEW)]
    body = {"conversation_id": one.conversation, "message": "a dosa"}
    url = f"{one.server.url}/api/chat"
    with httpx.stream("POST", url, json=body, headers=one.headers, **NO_TLS) as response:
        next(response.iter_lines())  # read one line, then hang up
    deadline = time.monotonic() + 10
    while not one.history()["preview"] and time.monotonic() < deadline:
        time.sleep(0.2)
    assert one.history()["preview"]["total"] == 343


def test_cookie_works(server, new_chat, model):
    one = new_chat()
    model.script = [AIMessage("Hello!")]
    body = {"conversation_id": "c1", "message": "hi"}
    with httpx.Client(cookies={api.COOKIE_NAME: one.token}, timeout=30, **NO_TLS) as http:
        assert '"Hello!"' in http.post(f"{server.url}/api/chat", json=body).text


@pytest.mark.parametrize(
    "body",
    [
        {"message": "hi"}, {"conversation_id": "a:b", "message": "hi"},
        {"conversation_id": "", "message": "hi"}, {"conversation_id": "c", "message": "  "},
        {"conversation_id": "c", "message": "x" * 1001}, {"conversation_id": "x" * 65, "message": "hi"},
    ],
)
def test_bad_chat_requests(server, new_chat, body):
    response = httpx.post(f"{server.url}/api/chat", json=body, headers=new_chat().headers, **NO_TLS)
    assert response.status_code == 422 and response.json()["error"]["code"] == "INVALID_INPUT"


def test_rate_limit_is_per_user(new_chat, model, monkeypatch):
    assert chat.chat_limiter.limit == 20
    monkeypatch.setattr(chat.chat_limiter, "limit", 1)
    alice, bob = new_chat(), new_chat()
    model.script = [AIMessage("Hello!"), AIMessage("Hello!")]
    alice.send("hi")
    refused = alice.post("hi")
    assert refused.status_code == 429 and int(refused.headers["retry-after"]) > 0
    bob.send("hi")


def test_rate_limit_for_the_whole_site(new_chat, model, monkeypatch):
    assert chat.site_limiter.limit == 60
    monkeypatch.setattr(chat.site_limiter, "limit", 1)
    alice, bob = new_chat(), new_chat()
    model.script = [AIMessage("Hello!")]
    alice.send("hi")
    assert bob.post("hi").status_code == 429 and not model.script


@pytest.mark.parametrize("key", [None, SecretStr("")])
def test_without_a_key_only_chat_is_unavailable(server, new_chat, monkeypatch, key):
    monkeypatch.setattr(settings, "gemini_api_key", key)
    one = new_chat()
    response = one.post("hi")
    assert response.status_code == 503 and response.json()["error"]["code"] == "CHAT_UNAVAILABLE"
    assert httpx.get(f"{server.url}/health", **NO_TLS).status_code == 200
    assert one.history()["messages"] == []


def test_order_events(server, new_chat, model, monkeypatch):
    monkeypatch.setattr(api, "ORDER_POLL_SECONDS", 0.1)
    one = new_chat()
    preview_dosa(model, one)
    order_id = one.send("yes")["order"][0]["id"]
    url = f"{server.url}/api/orders/{order_id}/events"
    assert httpx.get(url, headers=new_chat().headers, **NO_TLS).status_code == 404

    def deliver():
        for _ in range(4):
            time.sleep(0.3)
            with transaction() as session:
                session.execute(update(Order).where(Order.id == order_id).values(next_transition_at=datetime.now(UTC)))
            with transaction() as session:
                advance_due_orders(session, datetime.now(UTC))

    with ThreadPoolExecutor(1) as pool:
        moving = pool.submit(deliver)
        stream = httpx.get(url, headers=one.headers, timeout=30, **NO_TLS).text
        moving.result()
    statuses = [json.loads(line[6:])["status"] for line in stream.splitlines() if line.startswith("data: ")]
    assert statuses == ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]


@pytest.mark.parametrize(("key", "loaded"), [(None, 0), (SecretStr(""), 0), (SecretStr("x"), 1)])
def test_gemini_is_loaded_at_startup(monkeypatch, key, loaded):
    loads = []
    monkeypatch.setattr(settings, "gemini_api_key", key)
    monkeypatch.setattr(chat, "create_model", lambda: loads.append(1))
    with TestClient(main.app) as client:
        assert len(loads) == loaded and client.get("/health").status_code == 200


def test_only_the_known_gemini_warning_is_silenced(new_chat, google, caplog):
    google.replies = [[[{"text": "Hello."}]]]
    new_chat().send("hi")
    assert "additionalProperties" not in caplog.text
    logger = logging.getLogger("langchain_google_genai._function_utils")
    logger.warning("Key 'other' is not supported in schema, ignoring")
    logger.warning("additionalProperties broke something else")
    assert "Key 'other'" in caplog.text and "broke something else" in caplog.text


def test_app_starts_without_a_key_or_checkpoint_tables(monkeypatch):
    monkeypatch.setattr(settings, "gemini_api_key", None)
    assert TestClient(main.app).get("/openapi.json").status_code == 200
