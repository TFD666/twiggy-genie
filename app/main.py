"""The web app. Run with: uvicorn app.main:app --loop asyncio:SelectorEventLoop

The loop matters on Windows, where the chat's database driver cannot use the default one.
"""

import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from http import HTTPStatus

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.exc import DataError, SQLAlchemyError
from starlette.exceptions import HTTPException

from app import chat, google, pages
from app.api import router
from app.commerce.simulator import advance_due_orders
from app.config import settings
from app.db import engine, transaction
from app.errors import CommerceError
from app.mcp_server import McpEndpoint, create_mcp_server

logger = logging.getLogger(__name__)

SIMULATOR_TICK_SECONDS = 2

# Every code not listed here is a broken policy rule or bad input: 422.
STATUS_BY_CODE = {
    "NOT_AUTHENTICATED": 401,
    "INVALID_LOGIN": 401,
    "USER_NOT_FOUND": 401,  # the account was deleted while its request was running
    "RESTAURANT_NOT_FOUND": 404,
    "DISH_NOT_FOUND": 404,
    "ORDER_NOT_FOUND": 404,
    "CONFIRMATION_NOT_FOUND": 404,
    "EVAL_TOKENS_DISABLED": 404,
    "EMAIL_TAKEN": 409,
    "CART_EMPTY": 409,
    "CART_CHANGED": 409,
    "CONFIRMATION_USED": 409,
    "CONFIRMATION_EXPIRED": 409,
    "RESTAURANT_CLOSED": 409,
    "DIFFERENT_RESTAURANT": 409,
    "CANNOT_CANCEL": 409,
    "CHAT_BUSY": 409,
    "RATE_LIMITED": 429,
    "CHAT_UNAVAILABLE": 503,
}


# Simulator


def simulator_tick() -> None:
    with transaction() as session:
        advance_due_orders(session, datetime.now(UTC))


async def run_simulator(stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.to_thread(simulator_tick)
        except Exception:
            logger.exception("Simulator tick failed, trying again")
        try:
            await asyncio.wait_for(stop.wait(), SIMULATOR_TICK_SECONDS)
        except TimeoutError:
            pass


@asynccontextmanager
async def lifespan(app: FastAPI):
    mcp = create_mcp_server()
    app.state.mcp_app = mcp.streamable_http_app()
    app.state.genie = chat.Genie()
    if chat.has_key():
        chat.create_model()  # loading Gemini's library takes seconds, so not during the first chat
    async with mcp.session_manager.run():
        stop = asyncio.Event()
        task = asyncio.create_task(run_simulator(stop)) if settings.simulator_enabled else None
        yield
        await app.state.genie.close()
        stop.set()
        if task:
            await task  # lets a running tick finish its transaction


app = FastAPI(title="Twiggy Genie", lifespan=lifespan)
app.include_router(router)
app.include_router(chat.router)
app.include_router(google.router)
app.include_router(pages.router)
app.mount("/static", StaticFiles(directory=pages.STATIC))
app.add_middleware(pages.SecurityHeaders)


@app.get("/health")
def get_health() -> dict[str, str]:
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError:
        logger.exception("Health check failed")
        raise HTTPException(503, "The database is not available.") from None
    return {"status": "ok"}


# Last, and as one exact route: a mount would redirect /mcp or swallow our own 404 errors.
app.add_route("/mcp", McpEndpoint(), include_in_schema=False)


# Errors: every one has the same shape


def error_response(
    status: int, code: str, message: str, details: dict | None = None, headers: dict | None = None
) -> JSONResponse:
    body = {"error": {"code": code, "message": message, "details": details or {}}}
    return JSONResponse(body, status_code=status, headers=headers)


@app.exception_handler(CommerceError)
def handle_commerce_error(request: Request, error: CommerceError) -> JSONResponse:
    status = STATUS_BY_CODE.get(error.code, 422)
    headers = {}
    if status == 401:
        headers["WWW-Authenticate"] = "Bearer"
    if status == 429:
        headers["Retry-After"] = str(error.details["retry_after"])
    return error_response(status, error.code, error.message, error.details, headers)


@app.exception_handler(RequestValidationError)
def handle_validation_error(request: Request, error: RequestValidationError) -> JSONResponse:
    # Only the place and the message: the raw input could be a password.
    fields = [
        {"field": ".".join(map(str, item["loc"])), "message": item["msg"]} for item in error.errors()
    ]
    return error_response(422, "INVALID_INPUT", "Some of the input is not valid.", {"fields": fields})


@app.exception_handler(DataError)
@app.exception_handler(UnicodeEncodeError)
def handle_unstorable_input(request: Request, error: Exception) -> JSONResponse:
    """Input the database cannot hold, such as a number that is too big or a null character."""
    return error_response(422, "INVALID_INPUT", "Some of the input is not valid.")


@app.exception_handler(HTTPException)
def handle_http_error(request: Request, error: HTTPException) -> JSONResponse:
    code = HTTPStatus(error.status_code).name
    return error_response(error.status_code, code, str(error.detail), headers=error.headers)


@app.exception_handler(Exception)
def handle_unexpected_error(request: Request, error: Exception) -> JSONResponse:
    logger.error("Unexpected error in %s %s", request.method, request.url.path, exc_info=error)
    # This answer is sent outside the middleware, so it needs the headers here.
    message = "Something went wrong. Please try again."
    return error_response(500, "INTERNAL_ERROR", message, headers=pages.headers_for(request.url.path))
