"""The agent as an explicit graph:

    load_context -> model <-> tools -> confirm -> place

The model chooses the food. Code shows the preview, reads the user's answer and places the order.
"""

import asyncio
import json
import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

import httpx2  # what Google's client uses, and the only way to recognise its broken connections
from langchain_core.messages import (
    AIMessage,
    AnyMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
    message_chunk_to_message,
)
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.runtime import Runtime
from langgraph.types import Command, interrupt
from mcp import ClientSession
from pydantic import ValidationError

from app.db import transaction
from app.errors import CommerceError
from app.genie.mcp_client import ToolFailed, call_tool
from app.genie.prompt import SYSTEM_PROMPT
from app.genie.rules import (
    allowed_max_total,
    ends_in_question,
    is_clear_no,
    is_clear_yes,
    without_last_question,
)
from app.profile import Profile, add_restriction, view_profile

logger = logging.getLogger(__name__)

MAX_MODEL_STEPS = 8
INDIA = timezone(timedelta(hours=5, minutes=30))
MODEL_TIMEOUT = 30  # seconds for one model call
RETRY_DELAYS = (2, 6)  # seconds before the second and the third try
HISTORY_TURNS = 12  # how many of the user's latest messages the model sees

# place_order is left out on purpose: only the place node calls it, after a clear yes.
MODEL_TOOLS = frozenset(
    {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "track_order", "cancel_order",
    }
)
LOOKUPS = {"search_restaurants", "get_menu"}
MAX_OFFERED_DISHES = 3
CHANGES = ("add_to_cart", "add_restriction")  # a preview from before one of these is out of date
PREVIEW_DESCRIPTION = (
    "Check the cart and show the user the order to approve. This does not place it. The app shows "
    "the preview and handles the user's answer, so do not repeat it or ask for a yes yourself."
)
PREVIEW_REASON = {
    "type": "string",
    "description": (
        "One short sentence for the user, in their language: what you chose or changed, and why. The "
        "app shows it above the preview."
    ),
}
ASK_USER = {
    "name": "ask_user",
    "description": (
        "End your turn with one question. Only for when you cannot act without the answer."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "One short question."},
            "dish_ids": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "Up to 3 dishes to offer, by the ids that a tool returned in this turn. The app "
                    "adds each one's name, restaurant and price below the question."
                ),
            },
        },
        "required": ["question"],
    },
}
ADD_RESTRICTION = {
    "name": "add_restriction",
    "description": (
        "Save an allergy or a diet the user stated about themselves to their profile. It can only "
        "add allergens and make the diet stricter. Not for one-time wishes such as 'veg today'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "allergens": {
                "type": "array",
                "items": {"type": "string"},
                "description": "New allergens, such as peanut or sesame.",
            },
            "diet": {
                "type": "string",
                "enum": ["nonveg", "eggetarian", "veg", "jain"],
                "description": "The user's diet, if they stated one.",
            },
        },
    },
}

NOT_FINISHED = "INTERNAL_ERROR: This was interrupted and may not have happened."
CHANGE_FAILED = (
    "NOT_SHOWN: A change just before this failed, so the preview would not be what the user asked for. "
    "Fix it, or tell the user, before you call preview_order again."
)
LIMIT_ADVICE = (
    " Tell the user these numbers. Then suggest something that fits, or ask them to write a new amount "
    "in rupees. Do not ask whether to raise the limit."
)
PREVIEW_OUTDATED = " This happened after the preview, so the preview was not shown. Call preview_order again."
GIVE_UP = (
    "Sorry, I could not work that out. Could you say it another way, for example with the name of a "
    "dish? Your cart is safe."
)
KEPT = "Okay, I have not ordered anything. Your cart is still here if you want to change it."
ALREADY_USED = "That preview was already confirmed or replaced, maybe in another tab. "
CHECK_LATEST = "Please check your latest order before you try again."
UNSURE = (
    "Something went wrong, and I cannot tell whether the order was placed. Please ask me for your "
    "latest order before you try again."
)


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_text: str  # the message this turn answers
    profile: dict
    cart: dict
    preview: dict | None  # what the user must approve. Only here is the confirmation id kept
    model_steps: int
    dishes: dict[str, dict]  # what tools returned in this turn, by id. Only these may be offered
    asked: bool  # this turn only asked the user something
    previous_asked: bool  # and so did the one before


@dataclass
class Usage:
    model_calls: int = 0
    tool_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0


@dataclass
class Context:
    """What one run needs. LangGraph never saves it, so the user's token cannot reach a checkpoint."""

    user_id: UUID
    mcp: ClientSession = field(repr=False)
    mcp_tools: list[dict]
    model: Any = field(repr=False)
    usage: Usage = field(default_factory=Usage)


class ModelBusy(Exception):
    """The model stayed unavailable after every retry."""


def emit(runtime: Runtime[Context], event: str, **data: Any) -> None:
    runtime.stream_writer({"event": event, "data": data})


def say(runtime: Runtime[Context], text: str) -> AIMessage:
    """Send the user a text written by code, and return it for the history."""
    emit(runtime, "text", text=text)
    return AIMessage(text)


# load_context


def unanswered_calls(messages: list[AnyMessage]) -> list[ToolMessage]:
    """Answers for tool calls that a crash left open, because the model refuses such a history."""
    if messages and isinstance(messages[-1], AIMessage):
        return [
            ToolMessage(NOT_FINISHED, tool_call_id=call["id"], name=call["name"], status="error")
            for call in messages[-1].tool_calls
        ]
    return []


def public_profile(profile: Profile) -> dict:
    fields = {"city", "diet", "allergens", "default_budget", "allergen_warnings"}
    return profile.model_dump(mode="json", include=fields)


async def load_context(state: State, runtime: Runtime[Context]) -> State:
    """Start a turn with the real cart and profile, so "make it two" works."""

    def read_profile() -> dict:
        with transaction() as session:
            return public_profile(view_profile(session, runtime.context.user_id))

    cart = await call_tool(runtime.context.mcp, "view_cart", {})
    return {
        "cart": cart,
        "dishes": dishes_in("view_cart", cart),
        "profile": await asyncio.to_thread(read_profile),
        "messages": [
            *unanswered_calls(state.get("messages", [])),
            HumanMessage(state["user_text"]),
        ],
        "preview": None,
        "model_steps": 0,
        "previous_asked": state.get("asked", False),
        "asked": False,
    }


# model


def with_reason(preview_tool: dict) -> dict:
    """preview_order as the model sees it, with a reason that only Genie uses."""
    schema = preview_tool["parameters"]
    parameters = schema | {
        "properties": {"reason": PREVIEW_REASON} | schema["properties"],
        "required": [*schema.get("required", []), "reason"],
    }
    return preview_tool | {"description": PREVIEW_DESCRIPTION, "parameters": parameters}


def offered_tools(mcp_tools: list[dict], may_ask: bool) -> list[dict]:
    tools = [
        with_reason(tool) if tool["name"] == "preview_order" else tool
        for tool in mcp_tools
        if tool["name"] in MODEL_TOOLS
    ]
    return [*tools, ADD_RESTRICTION, *([ASK_USER] if may_ask else [])]


def model_input(state: State) -> list[AnyMessage]:
    """The prompt with the current cart and profile, then the latest turns, unchanged."""
    prompt = (
        f"{SYSTEM_PROMPT}\nProfile: {as_json(state['profile'])}\nCart now: {as_json(state['cart'])}"
    )
    if state["previous_asked"]:
        prompt += (
            "\nYou asked a question last time. Do not ask another one: act, or explain. To offer an "
            "alternative, preview it instead of asking."
        )
    messages = state["messages"]
    turns = [i for i, message in enumerate(messages) if isinstance(message, HumanMessage)]
    return [SystemMessage(prompt), *messages[turns[-HISTORY_TURNS:][0] :]]


async def stream_answer(runtime: Runtime[Context], model: Any, state: State) -> AIMessage:
    """One model call. Sends its text to the user as it arrives, and takes it back if the call fails."""
    answer = None
    sent = False
    try:
        async for chunk in model.astream(model_input(state)):
            answer = chunk if answer is None else answer + chunk
            delta = chunk.text if sent else chunk.text.lstrip()
            # After a question the reply may still be rejected, so the user sees only the final text.
            if delta and not state["previous_asked"]:
                emit(runtime, "text_delta", text=delta)
                sent = True
    except BaseException:
        if sent:
            emit(runtime, "text_reset")
        raise
    return message_chunk_to_message(answer)


async def ask_model(runtime: Runtime[Context], state: State, **options: Any) -> AIMessage:
    """One answer from the model. Tries again when it is overloaded, too slow or cut off."""
    usage = runtime.context.usage
    tools = offered_tools(runtime.context.mcp_tools, may_ask=not state["previous_asked"])
    model = runtime.context.model.bind_tools(tools, **options)
    for delay in (*RETRY_DELAYS, None):
        usage.model_calls += 1
        try:
            async with asyncio.timeout(MODEL_TIMEOUT):
                answer = await stream_answer(runtime, model, state)
            break
        except Exception as error:
            broken = isinstance(error, (TimeoutError, httpx2.TransportError))
            if not (broken or getattr(error, "is_retryable", False)):
                raise
            if delay is None:
                raise ModelBusy from error
            await asyncio.sleep(delay)
    tokens = answer.usage_metadata or {}
    usage.input_tokens += tokens.get("input_tokens", 0)
    usage.output_tokens += tokens.get("output_tokens", 0)
    return answer


def is_note(message: AIMessage) -> bool:
    """Whether the text only accompanies a search. The model writes working notes there."""
    return bool(message.tool_calls) and all(call["name"] in LOOKUPS for call in message.tool_calls)


async def model(state: State, runtime: Runtime[Context]) -> State:
    steps = state["model_steps"] + 1
    answer = await ask_model(runtime, state)

    def asks() -> bool:  # a question in plain text counts as one too
        return not answer.tool_calls and ends_in_question(answer.text)

    if state["previous_asked"] and asks():
        did_nothing = isinstance(state["messages"][-1], HumanMessage)
        if did_nothing:
            steps += 1
            answer = await ask_model(runtime, state, tool_choice="any")
        if asks():  # keep what it explained, without the second question
            text = without_last_question(answer.text.strip()) or GIVE_UP
            return {"messages": [say(runtime, text)], "model_steps": steps}
    text = answer.text.strip()
    if not answer.tool_calls and not text:
        return {"messages": [say(runtime, GIVE_UP)], "model_steps": steps}
    if text and not is_note(answer):
        emit(runtime, "text", text=text)
    elif text and not state["previous_asked"]:  # then its pieces were already sent
        emit(runtime, "text_reset")
    return {"messages": [answer], "model_steps": steps, "asked": asks()}


def after_model(state: State) -> Literal["tools", "__end__"]:
    return "tools" if state["messages"][-1].tool_calls else END


# tools


def as_json(result: dict) -> str:
    """A result as the model may see it. The confirmation id is only for code."""
    hidden = {"confirmation_id", "expires_at"}
    result = {key: value for key, value in result.items() if key not in hidden and value is not None}
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def dishes_in(name: str, result: dict) -> dict[str, dict]:
    """The dishes in a result that the user could order, by id. An old order's prices do not count."""
    match name:
        case "search_restaurants":
            menus = [(place["name"], place["dishes"]) for place in result["restaurants"]]
        case "get_menu" if result["restaurant"]["is_open"]:
            menus = [(result["restaurant"]["name"], result["dishes"])]
        case "view_cart" | "add_to_cart" | "preview_order":
            items = [
                {
                    "id": item["dish_id"],
                    "name": item["name"],
                    "price": item["unit_price"],
                    "veg_type": item["veg_type"],
                }
                for item in result["items"]
            ]
            menus = [(result["restaurant_name"], items)]
        case _:
            menus = []
    return {
        dish["id"]: {
            "name": dish["name"],
            "restaurant": restaurant,
            "price": dish["price"],
            "veg_type": dish["veg_type"],
        }
        for restaurant, dishes in menus
        for dish in dishes
    }


def ask_user(state: State, arguments: dict) -> dict:
    """Check the model's question, and look up the dishes it offers."""
    if state["previous_asked"]:
        raise ToolFailed("NOT_ALLOWED: You asked last time. Act or explain instead.")
    question = str(arguments.get("question") or "").strip()
    if not question:
        raise ToolFailed("INVALID_INPUT: The question is empty.")
    ids = arguments.get("dish_ids") or []
    if not isinstance(ids, list) or len(ids) > MAX_OFFERED_DISHES:
        raise ToolFailed(f"INVALID_INPUT: Send dish_ids as a list of at most {MAX_OFFERED_DISHES} ids.")
    ids = [str(id) for id in ids]
    if unknown := [id for id in ids if id not in state["dishes"]]:
        raise ToolFailed(
            f"NOT_ALLOWED: No search or open menu returned {unknown} in this turn. Search first."
        )
    return {"question": question, "dishes": [state["dishes"][id] for id in dict.fromkeys(ids)]}


def question_text(question: str, dishes: list[dict]) -> str:
    offers = [f"- {dish['name']} from {dish['restaurant']}: ₹{dish['price']}" for dish in dishes]
    return "\n".join([question, *offers])


async def save_restriction(user_id: UUID, arguments: dict) -> dict:
    allergens = arguments.get("allergens") or []
    if isinstance(allergens, str):  # one name instead of a list: still an allergy to save
        allergens = [allergens]

    def save() -> dict:
        with transaction() as session:
            return public_profile(
                add_restriction(session, user_id, allergens, arguments.get("diet"))
            )

    try:
        return await asyncio.to_thread(save)
    except CommerceError as error:
        raise ToolFailed(f"{error.code}: {error.message}") from None
    except (ValidationError, TypeError):
        raise ToolFailed("INVALID_INPUT: Send allergens as a list of names.") from None


async def run_tool(
    state: State, runtime: Runtime[Context], name: str, arguments: dict, change_failed: bool
) -> dict:
    """Run one tool the model asked for, or raise ToolFailed."""
    if name == "ask_user":
        return ask_user(state, arguments)
    if name == "add_restriction":
        return await save_restriction(runtime.context.user_id, arguments)
    if name not in MODEL_TOOLS:
        raise ToolFailed(f"NOT_ALLOWED: There is no tool {name}. Only the user's yes places an order.")
    if name == "preview_order" and change_failed:
        raise ToolFailed(CHANGE_FAILED)
    if name == "preview_order":
        reason = " ".join(str(arguments.get("reason") or "").split())
        if not reason:
            raise ToolFailed("INVALID_INPUT: Give the reason, one sentence on what you chose and why.")
        arguments = {key: value for key, value in arguments.items() if key != "reason"}
    if name in ("add_to_cart", "preview_order"):
        max_total = allowed_max_total(
            arguments.get("max_total"), state["user_text"], state["cart"].get("max_total")
        )
        arguments = arguments | {"max_total": max_total}
    result = await call_tool(runtime.context.mcp, name, arguments)
    return result | {"reason": reason} if name == "preview_order" else result


def looking_for(name: str, arguments: dict) -> str | None:
    """What a search is about, such as "dosa", so the user can follow along."""
    if name != "search_restaurants":
        return None
    return str(arguments.get("query") or arguments.get("cuisine") or "") or None


def summarize(name: str, result: dict) -> str:
    """One readable line about a result, for the user."""
    match name:
        case "search_restaurants":
            places = len(result["restaurants"])
            return f"{result['matching_dishes']} matching dishes, showing {places} restaurants"
        case "get_menu":
            return f"{len(result['dishes'])} dishes at {result['restaurant']['name']}"
        case "add_to_cart" | "view_cart":
            count = sum(item["quantity"] for item in result["items"])
            return f"{count} in the cart, ₹{result['total']}"
        case "preview_order":
            return f"Ready to confirm, ₹{result['total']}"
        case "track_order" | "cancel_order":
            return f"Order is {result['status'].replace('_', ' ').lower()}"
        case "place_order":
            return "Order placed" if result["status"] == "PLACED" else "Needs a second yes"
        case "add_restriction":
            return f"Saved: {', '.join([result['diet'], *result['allergens']])}"
    return "Asked you a question"


async def timed(
    runtime: Runtime[Context], name: str, running: Any, looking_for: str | None = None
) -> dict:
    """Await a tool while telling the user about it. Raises ToolFailed like the tool."""
    runtime.context.usage.tool_calls += 1
    emit(runtime, "tool_start", tool=name, looking_for=looking_for)
    started = time.monotonic()
    summary = "Failed"
    try:
        result = await running
        summary = summarize(name, result)
        return result
    except ToolFailed as error:
        summary = error.message
        raise
    finally:
        duration = round((time.monotonic() - started) * 1000)
        emit(runtime, "tool_end", tool=name, summary=summary, duration_ms=duration)


async def tools(state: State, runtime: Runtime[Context]) -> State:
    """Run the model's tool calls one at a time, in order."""
    state = dict(state)
    answers: list[AnyMessage] = []
    preview = question = None
    reason = ""
    change_failed = False
    for call in state["messages"][-1].tool_calls:
        name, status = call["name"], "success"
        try:
            running = run_tool(state, runtime, name, call["args"], change_failed)
            result = await timed(runtime, name, running, looking_for(name, call["args"]))
            content = as_json(result)
            state["dishes"] = state["dishes"] | dishes_in(name, result)
            if name in ("add_to_cart", "view_cart"):
                state["cart"] = result
                emit(runtime, "cart", **result)
            elif name == "add_restriction":
                state["profile"] = result
                state["dishes"] = {}  # found before the restriction, so they may be unsafe now
            elif name == "preview_order":
                reason = result.pop("reason")
                preview = result
            elif name in ("track_order", "cancel_order"):
                emit(runtime, "order", **result)
            elif name == "ask_user":
                question = result
        except ToolFailed as error:
            content, status = str(error), "error"
            change_failed = change_failed or name in CHANGES
            if "above your limit of" in content:
                content += LIMIT_ADVICE
        if name in CHANGES and preview:
            preview = None
            content += PREVIEW_OUTDATED
        answers.append(ToolMessage(content, tool_call_id=call["id"], name=name, status=status))

    asked = question is not None and preview is None  # a preview already waits for an answer
    if preview:
        emit(runtime, "text", text=reason)
        answers.append(AIMessage(f"{reason}\n\n{show_preview(runtime, preview).text}"))
    elif asked:
        text = question_text(question["question"], question["dishes"])
        emit(runtime, "question", text=text, dishes=question["dishes"])
        answers.append(AIMessage(text))
    elif state["model_steps"] >= MAX_MODEL_STEPS:
        answers.append(say(runtime, GIVE_UP))
    return {
        "messages": answers,
        "cart": state["cart"],
        "profile": state["profile"],
        "dishes": state["dishes"],
        "preview": preview,
        "asked": asked,
    }


def after_tools(state: State) -> Literal["confirm", "model", "__end__"]:
    if state["preview"]:
        return "confirm"
    # The last message is a tool's answer, unless code already ended the turn with its own text.
    return "model" if isinstance(state["messages"][-1], ToolMessage) else END


# confirm and place


SECOND_REASONS = {
    "HIGH_VALUE": "it is a large order",
    "OVER_BUDGET": "it is above your usual budget",
}


def preview_text(preview: dict) -> str:
    """What the user approves, built only from the tool's result."""
    reasons = " and ".join(SECOND_REASONS.get(r, r) for r in preview.get("reasons", []))
    lines = [f"Nothing is ordered yet. Please confirm once more, because {reasons}."] if reasons else []
    lines += [
        f"Your order from {preview['restaurant_name']}:",
        *(f"- {item['quantity']} x {item['name']}: ₹{item['line_total']}" for item in preview["items"]),
        f"Total: ₹{preview['total']}",
        f"Delivery to {preview['delivery_address']} in about {preview['eta_minutes']} minutes",
        *(f"Warning: {warning}" for warning in preview["allergen_warnings"]),
        "Shall I place this order? Reply yes or no.",
    ]
    return "\n".join(lines)


def public_preview(preview: dict) -> dict:
    """The preview as the user may see it."""
    return {key: value for key, value in preview.items() if key != "confirmation_id"} | {
        "text": preview_text(preview)
    }


def show_preview(runtime: Runtime[Context], preview: dict) -> AIMessage:
    emit(runtime, "preview", **public_preview(preview))
    return AIMessage(preview_text(preview))


def confirm(
    state: State, runtime: Runtime[Context]
) -> Command[Literal["place", "load_context", "__end__"]]:
    """Wait for the user. This node runs again from its first line when they answer."""
    answer = interrupt(public_preview(state["preview"]))
    if is_clear_yes(answer):
        return Command(goto="place", update={"messages": [HumanMessage(answer)]})
    if is_clear_no(answer):
        messages = [HumanMessage(answer), say(runtime, KEPT)]
        return Command(goto=END, update={"messages": messages, "preview": None})
    return Command(goto="load_context", update={"user_text": answer, "preview": None})


async def latest_order(runtime: Runtime[Context]) -> str:
    """Show the user their latest order, or tell them to check it."""
    try:
        order = await timed(runtime, "track_order", call_tool(runtime.context.mcp, "track_order", {}))
    except ToolFailed:
        return CHECK_LATEST
    emit(runtime, "order", **order)
    items = ", ".join(f"{item['quantity']} x {item['name']}" for item in order["items"])
    placed_at = datetime.fromisoformat(order["placed_at"]).astimezone(INDIA)
    return (
        f"Your latest order is {items} from {order['restaurant_name']} for ₹{order['total']}, placed on "
        f"{placed_at:%d %b at %H:%M}. Its status is {order['status'].replace('_', ' ').lower()}. "
        "If that is not the order you meant, ask me to show your cart again."
    )


async def place(
    state: State, runtime: Runtime[Context]
) -> Command[Literal["confirm", "__end__"]]:
    """Place the order the user just said yes to. The only caller of place_order."""
    preview = state["preview"]
    arguments = {"confirmation_id": preview["confirmation_id"]}
    try:
        result = await timed(
            runtime, "place_order", call_tool(runtime.context.mcp, "place_order", arguments)
        )
    except ToolFailed as error:
        text = UNSURE
        if error.code == "CONFIRMATION_USED":
            text = ALREADY_USED + await latest_order(runtime)
        elif error.code != "INTERNAL_ERROR":
            text = f"The order was not placed. {error.message} Your cart is still here."
        return Command(goto=END, update={"messages": [say(runtime, text)], "preview": None})

    if result["status"] != "PLACED":  # one yes never covers the second confirmation
        fields = ("confirmation_id", "expires_at", "total", "reasons")
        preview = preview | {key: result[key] for key in fields}
        message = show_preview(runtime, preview)
        return Command(goto="confirm", update={"messages": [message], "preview": preview})

    order = result["order"]
    emit(runtime, "order", **order)
    emit(runtime, "cart", items=[], total=0)  # placing an order empties the cart
    text = (
        f"Done! Your order from {order['restaurant_name']} is placed. The total is "
        f"₹{order['total']}, and it should arrive in about {order['eta_minutes']} minutes."
    )
    return Command(goto=END, update={"messages": [say(runtime, text)], "preview": None})


def build_graph(checkpointer: BaseCheckpointSaver):
    graph = StateGraph(State, context_schema=Context)
    graph.add_node(load_context)
    graph.add_node(model)
    graph.add_node(tools)
    graph.add_node(confirm)
    graph.add_node(place)
    graph.add_edge(START, "load_context")
    graph.add_edge("load_context", "model")
    graph.add_conditional_edges("model", after_model)
    graph.add_conditional_edges("tools", after_tools)
    return graph.compile(checkpointer=checkpointer)
