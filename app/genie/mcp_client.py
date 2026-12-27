"""Genie's only way to the commerce tools: our own MCP server, over HTTP, as the user."""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import timedelta

import httpx
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from app.config import settings

logger = logging.getLogger(__name__)

TIMEOUT_SECONDS = 30


class ToolFailed(Exception):
    """A tool refused or broke. The text is "CODE: message", safe to show."""

    @property
    def code(self) -> str:
        return str(self).partition(":")[0]

    @property
    def message(self) -> str:
        return str(self).partition(": ")[2]


@asynccontextmanager
async def connect(token: str) -> AsyncIterator[ClientSession]:
    url = settings.mcp_url or f"http://127.0.0.1:{settings.port}/mcp"
    async with (
        httpx.AsyncClient(
            headers={"Authorization": f"Bearer {token}"},
            timeout=TIMEOUT_SECONDS,
            verify=url.startswith("https:"),  # loading certificates for plain HTTP blocks for 0.5 s
            trust_env=False,  # never send the token through a proxy
        ) as http,
        streamable_http_client(url, http_client=http) as (read, write, _),
        ClientSession(
            read, write, read_timeout_seconds=timedelta(seconds=TIMEOUT_SECONDS)
        ) as session,
    ):
        await session.initialize()
        yield session


async def list_tools(session: ClientSession) -> list[dict]:
    """The server's tools, in the form the model takes them."""
    return [
        {"name": tool.name, "description": tool.description, "parameters": tool.inputSchema}
        for tool in (await session.list_tools()).tools
    ]


async def call_tool(session: ClientSession, name: str, arguments: dict) -> dict:
    """Return the tool's result, or raise ToolFailed."""
    try:
        result = await session.call_tool(name, arguments)
    except Exception as error:  # the connection broke or timed out
        logger.error("Calling %s failed: %s", name, type(error).__name__)
        raise ToolFailed("INTERNAL_ERROR: Something went wrong. Please try again.") from None
    if result.isError:
        raise ToolFailed(result.content[0].text)
    return result.structuredContent
