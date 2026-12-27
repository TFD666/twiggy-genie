"""The chat routes, and the class that runs Genie's turns and keeps its conversations."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from dataclasses import asdict
from functools import lru_cache
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Path, Request
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.types import Command
from psycopg import AsyncConnection
from psycopg.rows import dict_row
from psycopg_pool import AsyncConnectionPool
from pydantic import BaseModel, StringConstraints
from sqlalchemy import make_url

from app.api import CurrentUser, event_stream, request_token
from app.config import settings
from app.errors import CommerceError
from app.genie import mcp_client
from app.genie.graph import Context, ModelBusy, Usage, build_graph, is_note
from app.models import SCHEMA
from app.rate_limit import RateLimiter

logger = logging.getLogger(__name__)

chat_limiter = RateLimiter(limit=20)  # messages a minute, per user

router = APIRouter(prefix="/api")

# Our tools forbid unknown arguments. Gemini has no such option, and its library says so for every
# tool on every call.
KNOWN_WARNING = "Key 'additionalProperties' is not supported in schema, ignoring"
logging.getLogger("langchain_google_genai._function_utils").addFilter(
    lambda record: record.getMessage() != KNOWN_WARNING
)


def has_key() -> bool:
    return bool(settings.gemini_api_key and settings.gemini_api_key.get_secret_value())


@lru_cache
def create_model() -> Any:
    from langchain_google_genai import ChatGoogleGenerativeAI

    # Genie retries by itself, so the library must not.
    return ChatGoogleGenerativeAI(
        model=settings.gemini_model,
        api_key=settings.gemini_api_key,
        vertexai=False,
        max_retries=1,
        require_finish_signal=True,  # a reply that was cut off is an error, not an answer
    )


async def use_our_schema(connection: AsyncConnection) -> None:
    """The checkpointer's tables have no schema name. Supabase may expose "public" through its API."""
    await connection.execute(f"SET search_path TO {SCHEMA}")


class Genie:
    """One for each app start."""

    def __init__(self) -> None:
        url = make_url(settings.database_url).set(drivername="postgresql")
        self._pool = AsyncConnectionPool(
            url.render_as_string(hide_password=False),
            kwargs={"autocommit": True, "prepare_threshold": None, "row_factory": dict_row},
            configure=use_our_schema,
            check=AsyncConnectionPool.check_connection,  # the Supabase pooler closes idle ones
            min_size=0,
            max_size=3,
            timeout=10,
            open=False,
        )
        self._graph = None
        self._setup = asyncio.Lock()
        self._running: dict[str, asyncio.Task] = {}

    async def graph(self):
        """The graph. Creates the checkpoint tables on first use, so the app starts without them."""
        async with self._setup:
            if self._graph is None:
                await self._pool.open()
                saver = AsyncPostgresSaver(self._pool)
                await saver.setup()
                self._graph = build_graph(saver)
        return self._graph

    async def close(self) -> None:
        for task in self._running.values():
            task.cancel()
        await asyncio.gather(*self._running.values(), return_exceptions=True)
        await self._pool.close()

    def start_turn(self, thread_id: str, user_id: UUID, token: str, message: str) -> asyncio.Queue:
        """Run one turn in its own task, so a lost connection cannot stop it halfway through."""
        if thread_id in self._running:
            raise CommerceError("CHAT_BUSY", "Genie is still answering your last message.")
        events: asyncio.Queue = asyncio.Queue()
        self._running[thread_id] = asyncio.create_task(
            self._run_turn(thread_id, user_id, token, message, events)
        )
        return events

    async def _run_turn(
        self, thread_id: str, user_id: UUID, token: str, message: str, events: asyncio.Queue
    ) -> None:
        started = time.monotonic()
        usage = Usage()
        try:
            graph = await self.graph()
            config = {"configurable": {"thread_id": thread_id}}
            async with mcp_client.connect(token) as mcp:
                context = Context(
                    user_id, mcp, await mcp_client.list_tools(mcp), create_model(), usage
                )
                waiting = (await graph.aget_state(config)).interrupts
                turn = Command(resume=message) if waiting else {"user_text": message}
                async for event in graph.astream(
                    turn, config, context=context, stream_mode="custom"
                ):
                    events.put_nowait(event)
        except Exception as error:
            while isinstance(error, ExceptionGroup):  # the MCP client wraps errors in groups
                error = error.exceptions[0]
            code, text = "INTERNAL_ERROR", "Something went wrong. Please send your message again."
            if isinstance(error, ModelBusy):
                code, text = "MODEL_BUSY", "Genie is very busy right now. Please try again in a minute."
            logger.error("A chat turn failed", exc_info=error)
            events.put_nowait({"event": "error", "data": {"code": code, "message": text}})
        finally:
            del self._running[thread_id]
            latency = round((time.monotonic() - started) * 1000)
            events.put_nowait({"event": "done", "data": asdict(usage) | {"latency_ms": latency}})
            events.put_nowait(None)


# Routes


ConversationId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,64}$")]
Message = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=1000)]


class ChatRequest(BaseModel):
    conversation_id: ConversationId
    message: Message


class ChatMessage(BaseModel):
    role: str
    text: str


class Conversation(BaseModel):
    messages: list[ChatMessage]
    preview: dict | None  # what still waits for a yes or a no


def thread_id_of(user_id: UUID, conversation_id: str) -> str:
    """Starts with the verified user, so nobody can open someone else's conversation."""
    return f"{user_id}:{conversation_id}"


@router.post("/chat")
async def post_chat(request: Request, user_id: CurrentUser, body: ChatRequest):
    """Send a message. Answers with Server-Sent Events, always ending with "done"."""
    if not has_key():
        raise CommerceError("CHAT_UNAVAILABLE", "The chat is not set up on this server.")
    chat_limiter.hit(str(user_id))
    events = request.app.state.genie.start_turn(
        thread_id_of(user_id, body.conversation_id), user_id, request_token(request), body.message
    )

    async def stream() -> AsyncIterator[dict]:
        while (event := await events.get()) is not None:
            yield event

    return event_stream(stream())


@router.get("/chat/{conversation_id}")
async def get_chat(
    request: Request, user_id: CurrentUser, conversation_id: Annotated[ConversationId, Path()]
) -> Conversation:
    graph = await request.app.state.genie.graph()
    config = {"configurable": {"thread_id": thread_id_of(user_id, conversation_id)}}
    state = await graph.aget_state(config)
    messages = [
        ChatMessage(role="user" if isinstance(message, HumanMessage) else "assistant", text=text)
        for message in state.values.get("messages", [])
        if isinstance(message, (HumanMessage, AIMessage))
        and (text := message.text.strip())
        and not (isinstance(message, AIMessage) and is_note(message))
    ]
    return Conversation(
        messages=messages, preview=state.interrupts[0].value if state.interrupts else None
    )
