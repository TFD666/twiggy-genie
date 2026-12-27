"""The agent as an explicit graph:

    load_context -> model <-> tools -> confirm -> place
                 -> act (a tapped card or button, without the model)

The model leads the conversation, and code guards the actions. A dish enters the cart only after the user has
seen it or gave Genie the choice, and code shows the preview, reads the yes and places the order.
"""

import asyncio
import json
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Annotated, Any, Literal, TypedDict
from uuid import UUID

import httpx2  # what Google's client uses, and the only way to recognise its broken connections
from langchain_core.exceptions import ModelRateLimitError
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
from app.genie.options import FILTERS, INSTEAD, find_options, whole_number
from app.genie.prompt import SYSTEM_PROMPT
from app.genie.rules import (
    allowed_max_total,
    asks_for_more,
    drops_limit,
    ends_in_question,
    hands_over,
    is_clear_no,
    is_clear_yes,
    is_vague,
    language_of,
    needs_cart,
    stated_limit,
)
from app.profile import Profile, add_restriction, view_profile

logger = logging.getLogger(__name__)

MAX_MODEL_STEPS = 8
INDIA = timezone(timedelta(hours=5, minutes=30))
MODEL_TIMEOUT = 30  # seconds for one model call
RETRY_DELAYS = (2, 6)  # seconds before the second and the third try
HISTORY_TOKENS = 6000  # about how much of the earlier conversation the model sees
EARLIER_DISHES = 30  # how many dishes from before the latest options the model sees

# place_order is left out on purpose: only the place node calls it, after a clear yes.
MODEL_TOOLS = frozenset(
    {
        "search_restaurants", "get_menu", "add_to_cart", "view_cart",
        "preview_order", "track_order", "cancel_order",
    }
)
LOOKUPS = {"search_restaurants", "get_menu"}
NOTE_TOOLS = LOOKUPS | {"show_options"}  # text that comes with these is only a working note
CHANGES = ("add_to_cart", "add_restriction")  # a preview from before one of these is out of date
PREVIEW_DESCRIPTION = (
    "Check the cart and show the user the order to approve. This does not place it. The app shows "
    "the preview and handles the user's answer, so do not repeat it or ask for a yes yourself."
)
PREVIEW_REASON = {
    "type": "string",
    "description": "Optional line for the user, in their language. The app shows it above the preview.",
}
ASK_USER = {
    "name": "ask_user",
    "description": "Ask the user one question and end your turn. To offer dishes, use show_options instead.",
    "parameters": {
        "type": "object",
        "properties": {"question": {"type": "string", "description": "One short question."}},
        "required": ["question"],
    },
}
WISHES = {
    "min_spice": {"type": "integer", "description": "1 to 5. Use 3 for spicy."},
    "max_spice": {"type": "integer", "description": "1 to 5. Use 1 for light or mild."},
    "max_total": {"type": "integer", "description": "The most the whole order may cost, in rupees."},
    "max_eta_minutes": {"type": "integer"},
    "min_rating": {"type": "number"},
    "veg_only": {"type": "boolean", "description": "For a wish such as 'veg today'."},
    "avoid": {
        "type": "array",
        "items": {"type": "string"},
        "description": "Foods the user does not want, as they appear in dish names, such as paneer.",
    },
}
SHOW_OPTIONS = {
    "name": "show_options",
    "description": (
        "Show the user real dishes as cards to pick from, and end your turn. The app searches, and fills in "
        "names, prices and places. It leaves out unsafe dishes and says what the city does not have."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "intro": {
                "type": "string",
                "description": (
                    "One or two friendly sentences above the cards, in the language of their latest message. The search runs "
                    "after you write this, so do not promise that everything was found."
                ),
            },
            "sections": {
                "type": "array",
                "description": "1 to 4. One for each food the user named, otherwise usually one.",
                "items": {
                    "type": "object",
                    "properties": {
                        "label": {"type": "string", "description": "A short heading."},
                        "query": {
                            "type": "string",
                            "description": "Words in the dish name, such as noodles. Leave out for a mood.",
                        },
                        "cuisine": {
                            "type": "string",
                            "description": (
                                "Biryani, Chinese, Desserts, Healthy, North Indian, Seafood, South Indian or "
                                "Street Food. Use Desserts for something sweet."
                            ),
                        },
                        "restaurant_id": {"type": "string", "description": "Only this place's menu."},
                        "max_price": {"type": "integer", "description": "For one dish, such as cheaper."},
                        "sort": {"type": "string", "enum": ["best", "cheapest", "fastest"]},
                        "quantity": {"type": "integer", "description": "How many, such as 2 for two people."},
                    },
                    "required": ["label"],
                },
            },
            "wishes": {
                "type": "object",
                "description": "What the user newly asked for. The app remembers it for this whole chat.",
                "properties": WISHES,
            },
            "drop_wishes": {
                "type": "array",
                "items": {"type": "string", "enum": list(WISHES)},
                "description": "Wishes the user took back.",
            },
            "more": {"type": "boolean", "description": "Leave out every dish that was already shown."},
        },
        "required": ["intro", "sections"],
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
LIMIT_ADVICE = " Only an amount that the user writes can raise the limit."
NOT_CHOSEN = (
    "NOT_CHOSEN: The user has not seen this dish yet, so it cannot go into the cart. Show it with "
    "show_options and let them pick."
)
ONE_QUESTION = "NOT_ALLOWED: You already asked a question in this turn."
PREVIEW_OUTDATED = " This happened after the preview, so the preview was not shown. Call preview_order again."
INSTEAD_INTRO = {
    "English": "I could not find that, but these are real dishes you can have.",
    "Hinglish": "Wo toh nahi mila, par ye dishes mil sakti hain.",
    "Hindi": "वह नहीं मिला, पर ये डिश मिल सकती हैं।",
}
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


REVIEW = {"label": "Review order", "action": {"type": "review"}}
ADD_MORE = {"label": "Add more", "action": {"type": "more"}}


class State(TypedDict, total=False):
    messages: Annotated[list[AnyMessage], add_messages]
    user_text: str  # the message this turn answers, empty after a tap
    action: dict | None  # what the user tapped instead of writing
    profile: dict
    cart: dict
    order: dict | None  # the latest one
    preview: dict | None  # what the user must approve. Only here is the confirmation id kept
    shown: dict[str, dict]  # every dish card of this chat, by id. Only these may enter the cart
    latest: list[str]  # the ids of the newest cards, in the order of their numbers
    wishes: dict  # what the user asked for in this chat, until they change it
    handed_over: bool  # the user lets Genie choose
    model_steps: int
    not_found: list[dict]  # searches of this turn without any dish
    added: bool  # this turn put something in the cart
    offer_new_cart: bool  # the last turn offered to replace the cart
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
    # Called when the model's daily quota is used up. Returns the backup model, or None without one.
    use_backup: Callable[[], Any | None] = field(default=lambda: None, repr=False)


class ModelBusy(Exception):
    """Gemini cannot answer now. The text is for the user."""


OVERLOADED = "Genie is very busy right now. Please try again in a minute."
CUT_OFF = "Genie had to stop halfway. Please check your cart, and send your message again."
USED_UP = "Genie has answered all it can for today. Please come back tomorrow."


def is_daily_quota(error: Exception) -> bool:
    """Google's quota ids say which limit was hit, such as GenerateRequestsPerDayPerProjectPerModel."""
    return isinstance(error, ModelRateLimitError) and "perday" in str(error).lower()


def emit(runtime: Runtime[Context], event: str, **data: Any) -> None:
    runtime.stream_writer({"event": event, "data": data})


def say(runtime: Runtime[Context], text: str, *choices: dict) -> AIMessage:
    """Send the user a text written by code, with buttons if there are any. Returns it for the history."""
    emit(runtime, "text", text=text)
    if choices:
        emit(runtime, "choices", choices=list(choices))
    return AIMessage(text, additional_kwargs={"choices": list(choices)} if choices else {})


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


def spoken_action(action: dict, shown: dict[str, dict]) -> str:
    """A tap as a message of the user, so the conversation reads like one."""
    dish = shown.get(action.get("dish_id"))
    match action["type"]:
        case "add" if action.get("new_cart"):
            return "Start a new cart"
        case "add" if dish:
            count = f"{action['quantity']} × " if action["quantity"] > 1 else ""
            return f"Add {count}{dish['name']} from {dish['restaurant']}"
        case "review":
            return "Review order"
        case "more":
            return "Add more"
        case "keep":
            return "Keep my cart"
    return "Add this dish"


async def latest_order_or_none(mcp: ClientSession) -> dict | None:
    try:
        return await call_tool(mcp, "track_order", {})
    except ToolFailed:
        return None  # there is none yet, and a failure here must not stop the chat


async def load_context(state: State, runtime: Runtime[Context]) -> State:
    """Start a turn with the real cart, order and profile, so "make it two" works."""

    def read_profile() -> dict:
        with transaction() as session:
            return public_profile(view_profile(session, runtime.context.user_id))

    mcp, text, action = runtime.context.mcp, state["user_text"], state.get("action")
    wishes = dict(state.get("wishes", {}))
    if (limit := stated_limit(text)) is not None:
        wishes["max_total"] = limit
    elif drops_limit(text):
        wishes.pop("max_total", None)
    asked = state.get("asked", False)
    shown = state.get("shown", {})
    return {
        "action": action,
        "cart": await call_tool(mcp, "view_cart", {}),
        "order": await latest_order_or_none(mcp),
        "profile": await asyncio.to_thread(read_profile),
        "messages": [
            *unanswered_calls(state.get("messages", [])),
            HumanMessage(spoken_action(action, shown) if action else text),
        ],
        "preview": None,
        "shown": shown,
        "latest": state.get("latest", []),
        "wishes": wishes,
        # "Surprise me", a question about it, "nonveg": the choice is still Genie's.
        "handed_over": hands_over(text) or (asked and state.get("handed_over", False)),
        "model_steps": 0,
        "added": False,
        "not_found": [],
        "previous_asked": asked,
        "asked": False,
    }


def after_context(state: State) -> Literal["act", "model"]:
    return "act" if state["action"] else "model"


# act: what a tap does, without the model


async def act(state: State, runtime: Runtime[Context]) -> Command[Literal["confirm", "__end__"]]:
    """Do what the user tapped. The dish is checked like one the model adds."""
    action, cart = state["action"], state["cart"]
    call = timed_call(runtime)
    update: dict = {"offer_new_cart": False}
    try:
        if action["type"] == "review":
            preview = await call("preview_order", {})
            update |= {"messages": [show_preview(runtime, preview)], "preview": preview}
            return Command(goto="confirm", update=update)
        if action["type"] == "more":
            message, found = await more_from_the_same_place(state, runtime)
            update |= found
        elif action["type"] == "keep":
            message = say(runtime, "Okay, your cart stays as it is.")
        elif action["dish_id"] not in state["shown"]:
            message = say(runtime, "I can only add dishes from the cards in this chat. What would you like to see?")
        else:
            dish = state["shown"][action["dish_id"]]
            arguments = {
                "dish_id": dish["id"],
                "quantity": action["quantity"],
                "max_total": state["wishes"].get("max_total"),
                "replace_cart": action["new_cart"],
            }
            cart = await call("add_to_cart", arguments)
            emit(runtime, "cart", **cart)
            text = f"Added {action['quantity']} × {dish['name']}. Your cart is now ₹{cart['total']}."
            message = say(runtime, text, REVIEW, ADD_MORE)
            update["cart"] = cart
    except ToolFailed as error:
        if error.code == "DIFFERENT_RESTAURANT":
            message = offer_new_cart(runtime, cart, state["shown"][action["dish_id"]], action["quantity"])
            update["offer_new_cart"] = True
        else:
            advice = " Write a new amount to change it." if "above your limit of" in error.message else ""
            message = say(runtime, error.message + advice)
    return Command(goto=END, update=update | {"messages": [message]})


def offer_new_cart(runtime: Runtime[Context], cart: dict, dish: dict, quantity: int) -> AIMessage:
    add = {"type": "add", "dish_id": dish["id"], "quantity": quantity, "new_cart": True}
    text = (
        f"Your cart has food from {cart['restaurant_name']}, and {dish['name']} is from {dish['restaurant']}. "
        "One order can only come from one place."
    )
    return say(
        runtime, text,
        {"label": "Start a new cart", "action": add}, {"label": "Keep my cart", "action": {"type": "keep"}},
    )


async def more_from_the_same_place(state: State, runtime: Runtime[Context]) -> tuple[AIMessage, dict]:
    """A cart holds one restaurant, so more food for it has to come from there."""
    cart = state["cart"]
    if not cart["items"]:
        return say(runtime, "Your cart is empty. What are you in the mood for?"), {}
    section = {"label": cart["restaurant_name"], "restaurant_id": cart["restaurant_id"]}
    try:
        return await present(state, runtime, "Here is what else they make.", [section], more=True, instead=False)
    except ToolFailed:
        return say(runtime, f"{cart['restaurant_name']} has nothing else that fits.", REVIEW), {}


def latest_text(state: State) -> str:
    return [message.text for message in state["messages"] if isinstance(message, HumanMessage)][-1]


async def show_instead(state: State, runtime: Runtime[Context]) -> tuple[AIMessage | None, dict]:
    """Cards for a turn that would end in words only, although its searches missed what the user wanted."""
    if not state["not_found"] or state["added"]:
        return None, {}
    try:
        return await present(state, runtime, "Here is what I found.", state["not_found"], more=False)
    except ToolFailed:
        return None, {}


async def present(
    state: State, runtime: Runtime[Context], intro: str, sections: list[dict], more: bool, instead: bool = True
) -> tuple[AIMessage, dict]:
    """Search, show the cards, and return the message and what changed in the state."""
    said = " ".join(m.text for m in state["messages"] if isinstance(m, HumanMessage))
    call = timed_call(runtime)
    sections = await find_options(call, sections, state["wishes"], state["shown"], more, said, instead)
    if sections[-1]["label"] == INSTEAD:  # the model wrote its intro before it knew
        intro = INSTEAD_INTRO.get(language_of(latest_text(state)), INSTEAD_INTRO["English"])
    options = {"intro": intro, "sections": sections}
    emit(runtime, "options", **options)
    cards = [card for section in sections for card in section["dishes"]]
    # The newest go last, so the model sees them last too.
    known = {id: card for id, card in state["shown"].items() if id not in {card["id"] for card in cards}}
    found = {"shown": known | {card["id"]: card for card in cards}, "latest": [card["id"] for card in cards]}
    return AIMessage(intro, additional_kwargs={"options": options}), found


# model


def with_reason(preview_tool: dict) -> dict:
    """preview_order as the model sees it, with a line for the user that only Genie uses."""
    schema = preview_tool["parameters"]
    parameters = schema | {
        "properties": {"reason": PREVIEW_REASON} | schema["properties"],
    }
    return preview_tool | {"description": PREVIEW_DESCRIPTION, "parameters": parameters}


def offered_tools(mcp_tools: list[dict]) -> list[dict]:
    tools = [
        with_reason(tool) if tool["name"] == "preview_order" else tool
        for tool in mcp_tools
        if tool["name"] in MODEL_TOOLS
    ]
    return [SHOW_OPTIONS, *tools, ADD_RESTRICTION, ASK_USER]


def must_ask(state: State) -> bool:
    """Whether the message asks for nothing at all. Code decides this, and the model words the question."""
    if state["previous_asked"] or state["model_steps"] > 0:
        return False
    empty = not state["cart"]["items"]
    return is_vague(state["user_text"]) or (empty and needs_cart(state["user_text"]))


def dish_line(dish: dict, number: int | None = None) -> str:
    facts = [
        dish["name"], dish["restaurant"], f"₹{dish['price']}", dish["veg_type"],
        f"spice {dish['spice_level']}/5", f"rated {dish['rating']}",
        f"{dish['eta_minutes']} min" if dish["eta_minutes"] else None,
        f"allergens: {', '.join(dish['allergens']) or 'none listed'}", f"id {dish['id']}",
    ]
    return (f"{number}. " if number else "- ") + ", ".join(fact for fact in facts if fact)


def situation(state: State) -> str:
    """What is true right now, so the model can answer about it without a tool."""
    shown, latest = state["shown"], state["latest"]
    earlier = [dish for id, dish in shown.items() if id not in latest][-EARLIER_DISHES:]
    cheapest = min(shown.values(), key=lambda dish: dish["price"], default=None)
    latest_message = latest_text(state)
    language = language_of(latest_message) or "the language of the user's latest message"
    order = state["order"] and {
        key: state["order"][key] for key in ("id", "restaurant_name", "status", "total", "placed_at", "eta_minutes")
    } | {"items": [f"{item['quantity']} x {item['name']}" for item in state["order"]["items"]]}
    parts = [
        "Right now",
        f"Profile: {as_json(state['profile'])}",
        f"Wishes in this chat: {as_json(state['wishes']) if state['wishes'] else 'none yet'}",
        "Newest options, as numbered on the cards:",
        *([dish_line(shown[id], number) for number, id in enumerate(latest, 1)] or ["none yet"]),
        *(["Shown earlier:", *map(dish_line, earlier)] if earlier else []),
        *([f"Cheapest of all these: {dish_line(cheapest)}"] if earlier else []),
        f"Cart: {as_json(state['cart']) if state['cart']['items'] else 'empty'}",
        f"Latest order: {as_json(order) if order else 'none'}",
        f"The user's latest message: {json.dumps(latest_message[:200], ensure_ascii=False)}",
        f"Write every reply, question and intro in {language}, whatever was used earlier.",
    ]
    return "\n".join(parts)


def recent(messages: list[AnyMessage]) -> list[AnyMessage]:
    """The latest turns that fit. Search results from earlier turns are left out, because they are old."""
    turns = [i for i, message in enumerate(messages) if isinstance(message, HumanMessage)]
    current = turns[-1]
    messages = [
        message.model_copy(update={"content": "(old result)"})
        if i < current and isinstance(message, ToolMessage) and message.name in LOOKUPS
        else message
        for i, message in enumerate(messages)
    ]
    start, size = current, 0
    for turn, end in zip(reversed(turns[:-1]), reversed(turns[1:]), strict=True):
        size += sum(len(message.text) + len(str(getattr(message, "tool_calls", ""))) for message in messages[turn:end])
        if size / 4 > HISTORY_TOKENS:  # about four letters to a token
            break
        start = turn
    return messages[start:]


def model_input(state: State) -> list[AnyMessage]:
    return [SystemMessage(f"{SYSTEM_PROMPT}\n{situation(state)}"), *recent(state["messages"])]


async def stream_answer(runtime: Runtime[Context], model: Any, state: State) -> AIMessage:
    """One model call. Sends its text to the user as it arrives, and takes it back if the call fails."""
    answer = None
    sent = False
    try:
        async for chunk in model.astream(model_input(state)):
            answer = chunk if answer is None else answer + chunk
            delta = chunk.text if sent else chunk.text.lstrip()
            if delta:
                emit(runtime, "text_delta", text=delta)
                sent = True
    except BaseException:
        if sent:
            emit(runtime, "text_reset")
        raise
    return message_chunk_to_message(answer)


async def ask_model(runtime: Runtime[Context], state: State) -> AIMessage:
    """One answer from the model. Tries again when it is overloaded, too slow or cut off."""
    usage = runtime.context.usage
    options = {"tool_choice": "ask_user"} if must_ask(state) else {}
    model = runtime.context.model.bind_tools(offered_tools(runtime.context.mcp_tools), **options)
    for delay in (*RETRY_DELAYS, None):
        usage.model_calls += 1
        try:
            async with asyncio.timeout(MODEL_TIMEOUT):
                answer = await stream_answer(runtime, model, state)
            break
        except Exception as error:
            if is_daily_quota(error):  # trying again is no use before tomorrow
                backup = runtime.context.use_backup()
                if backup is None:
                    raise ModelBusy(USED_UP) from error
                if state["model_steps"]:  # one turn never mixes two models
                    raise ModelBusy(CUT_OFF) from error
                runtime.context.model, runtime.context.use_backup = backup, lambda: None
                return await ask_model(runtime, state)
            broken = isinstance(error, (TimeoutError, httpx2.TransportError))
            if not (broken or getattr(error, "is_retryable", False)):
                raise
            if delay is None:
                raise ModelBusy(OVERLOADED) from error
            await asyncio.sleep(delay)
    tokens = answer.usage_metadata or {}
    usage.input_tokens += tokens.get("input_tokens", 0)
    usage.output_tokens += tokens.get("output_tokens", 0)
    return answer


def is_note(message: AIMessage) -> bool:
    """Whether the text only accompanies a search. The model writes working notes there."""
    return bool(message.tool_calls) and all(call["name"] in NOTE_TOOLS for call in message.tool_calls)


async def model(state: State, runtime: Runtime[Context]) -> State:
    steps = state["model_steps"] + 1
    answer = await ask_model(runtime, state)
    text = answer.text.strip()
    if not answer.tool_calls and not text:
        return {"messages": [say(runtime, GIVE_UP)], "model_steps": steps}
    if text and not is_note(answer):
        emit(runtime, "text", text=text)
    elif text:  # its pieces were already sent
        emit(runtime, "text_reset")
    if not answer.tool_calls and state["added"] and state["cart"]["items"]:
        emit(runtime, "choices", choices=[REVIEW, ADD_MORE])
        answer.additional_kwargs["choices"] = [REVIEW, ADD_MORE]
    asked = not answer.tool_calls and ends_in_question(text)
    update = {"messages": [answer], "model_steps": steps, "asked": asked}
    if not answer.tool_calls:
        cards, found = await show_instead(state, runtime)
        if cards:
            update |= found | {"messages": [answer, cards]}
    return update


def after_model(state: State) -> Literal["tools", "__end__"]:
    return "tools" if state["messages"][-1].tool_calls else END


# tools


def as_json(result: dict) -> str:
    """A result as the model may see it. The confirmation id is only for code."""
    hidden = {"confirmation_id", "expires_at"}
    result = {key: value for key, value in result.items() if key not in hidden and value is not None}
    return json.dumps(result, ensure_ascii=False, separators=(",", ":"))


def new_wishes(state: State, arguments: dict) -> dict:
    """The wishes of this chat with the model's changes. Everything it does not mention stays."""
    known, asked = state["wishes"], arguments.get("wishes") or {}
    # 0 and "" are how the model leaves something out.
    given = {key: value for key, value in asked.items() if key in WISHES and value}
    avoid = [str(food) for food in given.pop("avoid", []) if food]
    for key, value in given.items():
        if key != "veg_only" and not (isinstance(value, (int, float)) and value > 0):
            raise ValueError(f"{key} is not a positive number")

    dropped = set(arguments.get("drop_wishes") or []) - {"max_total"}  # only the user's words lift the limit
    if asked.get("veg_only") is False:
        dropped.add("veg_only")
    wishes = {key: value for key, value in known.items() if key not in dropped} | given
    if "max_total" in given:
        wishes["max_total"] = allowed_max_total(given["max_total"], state["user_text"], known.get("max_total"))
    if avoid:
        wishes["avoid"] = list(dict.fromkeys([*known.get("avoid", []), *avoid]))
    if wishes.get("min_spice", 0) > wishes.get("max_spice", 5):  # "something lighter" after "spicy"
        wishes.pop("min_spice" if "max_spice" in given else "max_spice")
    return wishes


async def show_options(state: State, runtime: Runtime[Context], arguments: dict) -> tuple[AIMessage, dict]:
    """Show the dishes the model asked for. Changes the wishes too, even when nothing is found."""
    intro = str(arguments.get("intro") or "").strip() or "Here is what I found."
    try:
        state["wishes"] = new_wishes(state, arguments)
        more = arguments.get("more") is True or asks_for_more(state["user_text"])
        sections = [dict(section) for section in arguments.get("sections") or []] or [{"label": "Options"}]
        return await present(state, runtime, intro, sections, more)
    except (TypeError, ValueError, AttributeError):
        raise ToolFailed("INVALID_INPUT: The sections or the wishes have the wrong form.") from None


def ask_user(arguments: dict, already_asked: bool) -> str:
    if already_asked:
        raise ToolFailed(ONE_QUESTION)
    question = str(arguments.get("question") or "").strip()
    if not question:
        raise ToolFailed("INVALID_INPUT: The question is empty.")
    return question


def was_chosen(state: State, arguments: dict) -> bool:
    """Whether this dish may enter the cart: the user has seen it, has it already, or let Genie choose."""
    in_order = state["order"]["items"] if state["order"] else []
    seen = {*state["shown"], *(item["dish_id"] for item in (*state["cart"]["items"], *in_order))}
    return state["handed_over"] or arguments.get("dish_id") in seen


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
    if name == "add_restriction":
        return await save_restriction(runtime.context.user_id, arguments)
    if name not in MODEL_TOOLS:
        raise ToolFailed(f"NOT_ALLOWED: There is no tool {name}. Only the user's yes places an order.")
    if name == "preview_order" and change_failed:
        raise ToolFailed(CHANGE_FAILED)
    if name == "add_to_cart" and not was_chosen(state, arguments):
        raise ToolFailed(NOT_CHOSEN)
    arguments = {key: value for key, value in arguments.items() if key != "reason"}
    if name in ("add_to_cart", "preview_order"):
        limit = state["wishes"].get("max_total") or state["cart"].get("max_total")
        max_total = allowed_max_total(arguments.get("max_total"), state["user_text"], limit)
        arguments |= {"max_total": max_total if max_total is not None else limit}
    if name == "add_to_cart":  # emptying the cart needs the user's yes to that offer
        arguments["replace_cart"] = bool(arguments.get("replace_cart")) and state.get("offer_new_cart", False)
    return await call_tool(runtime.context.mcp, name, arguments)


def looking_for(name: str, arguments: dict) -> str | None:
    """What a search is about, such as "dosa", so the user can follow along."""
    if name != "search_restaurants":
        return None
    return str(arguments.get("query") or arguments.get("cuisine") or "") or None


def summarize(name: str, result: dict) -> str:
    """One readable line about a result, for the user."""
    match name:
        case "search_restaurants":
            return f"{result['matching_dishes']} matching dishes"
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
    return "Done"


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


def timed_call(runtime: Runtime[Context]):
    """Calls MCP tools for code, and tells the user about each one."""

    async def call(name: str, arguments: dict) -> dict:
        running = call_tool(runtime.context.mcp, name, arguments)
        return await timed(runtime, name, running, looking_for(name, arguments))

    return call


async def tools(state: State, runtime: Runtime[Context]) -> State:
    """Run the model's tool calls one at a time, in order."""
    state = dict(state)
    answers: list[AnyMessage] = []
    preview = question = options = conflict = None
    reason = ""
    change_failed = False
    for call in state["messages"][-1].tool_calls:
        name, arguments, status = call["name"], call["args"], "success"
        try:
            if name == "show_options":  # its searches are shown as steps
                options, found = await show_options(state, runtime, arguments)
                state |= found
                notes = [section["note"] for section in options.additional_kwargs["options"]["sections"]]
                content = as_json({"cards_shown": len(state["latest"]), "missing": [note for note in notes if note]})
            elif name == "ask_user":
                question = ask_user(arguments, question is not None)
                content = "Asked."
            else:
                running = run_tool(state, runtime, name, arguments, change_failed)
                result = await timed(runtime, name, running, looking_for(name, arguments))
                content = as_json(result)
                if name == "search_restaurants" and not result["matching_dishes"]:
                    wanted = {key: arguments[key] for key in ("query", "cuisine", *FILTERS) if arguments.get(key)}
                    if wanted.get("query") or wanted.get("cuisine"):
                        label = wanted.get("query") or wanted["cuisine"]
                        state["not_found"] = [*state["not_found"], wanted | {"label": label}]
                if name in ("add_to_cart", "view_cart"):
                    state["cart"] = result
                    emit(runtime, "cart", **result)
                if name == "add_to_cart":
                    state["added"] = True
                    if result.get("max_total"):
                        state["wishes"] = state["wishes"] | {"max_total": result["max_total"]}
                elif name == "add_restriction":
                    state["profile"] = result
                    state["shown"], state["latest"] = {}, []  # they may be unsafe now
                elif name == "preview_order":
                    preview, reason = result, " ".join(str(arguments.get("reason") or "").split())
                elif name in ("track_order", "cancel_order"):
                    state["order"] = result
                    emit(runtime, "order", **result)
        except ToolFailed as error:
            content, status = str(error), "error"
            change_failed = change_failed or name in CHANGES
            if error.code == "DIFFERENT_RESTAURANT" and arguments.get("dish_id") in state["shown"]:
                conflict = state["shown"][arguments["dish_id"]], whole_number(arguments.get("quantity"), 1, 50)
            if "above your limit of" in content:
                content += LIMIT_ADVICE
        if name in CHANGES and preview:
            preview = None
            content += PREVIEW_OUTDATED
        answers.append(ToolMessage(content, tool_call_id=call["id"], name=name, status=status))

    asked = question is not None and preview is None  # a preview already waits for an answer
    if asked and not options:
        options, found = await show_instead(state, runtime)
        state |= found
    if preview:
        if reason:
            emit(runtime, "text", text=reason)
        text = show_preview(runtime, preview).text
        answers.append(AIMessage(f"{reason}\n\n{text}" if reason else text))
    elif conflict and not options:
        answers.append(offer_new_cart(runtime, state["cart"], *conflict))
    elif options or asked:
        if options:
            answers.append(options)
        if asked:
            emit(runtime, "question", text=question)
            answers.append(AIMessage(question))
    elif state["model_steps"] >= MAX_MODEL_STEPS:
        answers.append(say(runtime, GIVE_UP))
    kept = ("cart", "profile", "order", "shown", "latest", "wishes", "added", "not_found")
    return {key: state[key] for key in kept} | {
        "messages": answers,
        "preview": preview,
        "asked": asked,
        "offer_new_cart": conflict is not None and not options and not preview,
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
    if isinstance(answer, dict):  # a tap on something else than yes or no
        return Command(goto="load_context", update={"user_text": "", "action": answer, "preview": None})
    if is_clear_yes(answer):
        return Command(goto="place", update={"messages": [HumanMessage(answer)]})
    if is_clear_no(answer):
        messages = [HumanMessage(answer), say(runtime, KEPT)]
        return Command(goto=END, update={"messages": messages, "preview": None})
    return Command(goto="load_context", update={"user_text": answer, "action": None, "preview": None})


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
    graph.add_node(act)
    graph.add_node(model)
    graph.add_node(tools)
    graph.add_node(confirm)
    graph.add_node(place)
    graph.add_edge(START, "load_context")
    graph.add_conditional_edges("load_context", after_context)
    graph.add_conditional_edges("model", after_model)
    graph.add_conditional_edges("tools", after_tools)
    return graph.compile(checkpointer=checkpointer)
