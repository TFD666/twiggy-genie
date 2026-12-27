"""The REST routes. Thin wrappers: every rule lives in the functions they call.

Each handler opens its own transaction, so the commit happens before the response is sent.
A FastAPI "yield" dependency would commit after it, when a failure can no longer be reported.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import PlainTextResponse, StreamingResponse
from pydantic import BaseModel

from app.auth import TOKEN_LIFETIME, create_token, login, verify_token
from app.commerce.cart import add_to_cart, view_cart
from app.commerce.orders import cancel_order, place_order, preview_order, track_order
from app.commerce.schemas import (
    CartView,
    Menu,
    OrderPreview,
    OrderView,
    PlaceOrderResult,
    SearchResult,
)
from app.commerce.search import get_menu, search_restaurants
from app.config import settings
from app.db import transaction
from app.errors import CommerceError
from app.profile import (
    EvalTokenRequest,
    Profile,
    ProfileUpdate,
    SignupRequest,
    create_eval_user,
    sign_up,
    update_profile,
    view_profile,
)
from app.rate_limit import RateLimiter

COOKIE_NAME = "twiggy_token"
ORDER_POLL_SECONDS = 2  # as often as the simulator moves orders

# Both count everyone together, per minute.
eval_limiter = RateLimiter(limit=120)
demo_limiter = RateLimiter(limit=20)  # its own, so the demo can never use up the eval tokens
signup_limiter = RateLimiter(limit=20)

router = APIRouter(prefix="/api")


def request_token(request: Request) -> str:
    """The token of a request. A bad header never falls back to the cookie."""
    header = request.headers.get("authorization")
    if header is None:
        return request.cookies.get(COOKIE_NAME, "")
    scheme, _, token = header.partition(" ")
    return token.strip() if scheme.lower() == "bearer" else ""


def current_user_id(request: Request) -> UUID:
    return verify_token(request_token(request))


CurrentUser = Annotated[UUID, Depends(current_user_id)]


# Accounts


class LoginRequest(BaseModel):
    email: str
    password: str


class SessionResponse(BaseModel):
    token: str
    profile: Profile


class EvalTokenResponse(BaseModel):
    token: str


DEMO_PROFILES = {
    "bengaluru": EvalTokenRequest(city="Bengaluru", diet="veg", allergens=["peanut"]),
    "mumbai": EvalTokenRequest(city="Mumbai", diet="jain"),
    "chennai": EvalTokenRequest(city="Chennai", diet="nonveg", allergens=["shellfish"]),
}


class DemoRequest(BaseModel):
    profile: Literal["bengaluru", "mumbai", "chennai"]


def set_token_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        COOKIE_NAME,
        token,
        max_age=int(TOKEN_LIFETIME.total_seconds()),
        httponly=True,
        samesite="lax",
        secure=settings.cookie_secure,
    )


@router.post("/auth/signup")
def post_signup(body: SignupRequest, response: Response) -> SessionResponse:
    signup_limiter.hit("everyone")
    with transaction() as session:
        user = sign_up(session, body)
        result = SessionResponse(token=create_token(user), profile=view_profile(session, user.id))
    set_token_cookie(response, result.token)
    return result


@router.post("/auth/login")
def post_login(body: LoginRequest, response: Response) -> SessionResponse:
    with transaction() as session:
        user = login(session, body.email, body.password)
        result = SessionResponse(token=create_token(user), profile=view_profile(session, user.id))
    set_token_cookie(response, result.token)
    return result


@router.post("/auth/logout", status_code=204)
def post_logout(response: Response) -> None:
    response.delete_cookie(
        COOKIE_NAME, httponly=True, samesite="lax", secure=settings.cookie_secure
    )


@router.get("/me")
def get_me(user_id: CurrentUser) -> Profile:
    with transaction() as session:
        return view_profile(session, user_id)


@router.get("/me/token")
def get_my_token(user_id: CurrentUser, request: Request) -> PlainTextResponse:
    """The user's own login token, to connect an AI assistant. Plain text, so no script needs it."""
    return PlainTextResponse(request_token(request), headers={"Cache-Control": "no-store"})


@router.patch("/me")
def patch_me(user_id: CurrentUser, body: ProfileUpdate) -> Profile:
    with transaction() as session:
        return update_profile(session, user_id, body)


def count_test_user(limiter: RateLimiter) -> None:
    """Refuse when throwaway users are turned off or too many were made this minute."""
    if not settings.eval_tokens_enabled:
        raise CommerceError("EVAL_TOKENS_DISABLED", "Test users are turned off on this server.")
    limiter.hit("everyone")


@router.post("/demo")
def post_demo(body: DemoRequest, response: Response) -> Profile:
    """Log in as a new user with a ready-made profile. Only the cookie carries the token."""
    count_test_user(demo_limiter)
    with transaction() as session:
        user = create_eval_user(session, DEMO_PROFILES[body.profile], name="Demo user")
        token, profile = create_token(user), view_profile(session, user.id)
    set_token_cookie(response, token)
    return profile


@router.post("/eval/token")
def post_eval_token(body: EvalTokenRequest) -> EvalTokenResponse:
    count_test_user(eval_limiter)
    with transaction() as session:
        return EvalTokenResponse(token=create_token(create_eval_user(session, body)))


# Restaurants


class SearchFilters(BaseModel):
    query: str | None = None
    cuisine: str | None = None
    veg_only: bool = False
    max_price: int | None = None
    min_rating: float | None = None
    max_eta_minutes: int | None = None
    min_spice: int | None = None
    max_spice: int | None = None
    limit: int = 10


@router.get("/restaurants")
def get_restaurants(user_id: CurrentUser, filters: Annotated[SearchFilters, Query()]) -> SearchResult:
    with transaction() as session:
        return search_restaurants(session, user_id, **filters.model_dump())


@router.get("/restaurants/{restaurant_id}/menu")
def get_restaurant_menu(user_id: CurrentUser, restaurant_id: str) -> Menu:
    with transaction() as session:
        return get_menu(session, user_id, restaurant_id)


# Cart


class CartItemRequest(BaseModel):
    dish_id: str
    quantity: int = 1
    mode: Literal["add", "set"] = "add"
    max_total: int | None = None
    replace_cart: bool = False


@router.get("/cart")
def get_cart(user_id: CurrentUser) -> CartView:
    with transaction() as session:
        return view_cart(session, user_id)


@router.post("/cart/items")
def post_cart_item(user_id: CurrentUser, body: CartItemRequest) -> CartView:
    with transaction() as session:
        return add_to_cart(session, user_id, **body.model_dump())


# Orders


class PreviewRequest(BaseModel):
    max_total: int | None = None


class PlaceOrderRequest(BaseModel):
    confirmation_id: str


@router.post("/orders/preview")
def post_order_preview(user_id: CurrentUser, body: PreviewRequest | None = None) -> OrderPreview:
    with transaction() as session:
        return preview_order(session, user_id, max_total=body.max_total if body else None)


@router.post("/orders")
def post_order(user_id: CurrentUser, body: PlaceOrderRequest) -> PlaceOrderResult:
    with transaction() as session:
        return place_order(session, user_id, body.confirmation_id)


@router.get("/orders/latest")
def get_latest_order(user_id: CurrentUser) -> OrderView:
    with transaction() as session:
        return track_order(session, user_id)


@router.get("/orders/{order_id}")
def get_order(user_id: CurrentUser, order_id: UUID) -> OrderView:
    with transaction() as session:
        return track_order(session, user_id, order_id)


def event_stream(events: AsyncIterator[dict]) -> StreamingResponse:
    """Send {"event", "data"} dicts as Server-Sent Events."""

    async def lines() -> AsyncIterator[str]:
        async for event in events:
            data = json.dumps(event["data"], ensure_ascii=False)  # always one line
            yield f"event: {event['event']}\ndata: {data}\n\n"

    headers = {"Cache-Control": "no-cache", "X-Accel-Buffering": "no"}
    return StreamingResponse(lines(), media_type="text/event-stream", headers=headers)


@router.get("/orders/{order_id}/events")
async def get_order_events(user_id: CurrentUser, order_id: UUID):
    """Stream every status of the order, past ones first, until it is delivered or cancelled."""

    def read() -> OrderView:
        with transaction() as session:
            return track_order(session, user_id, order_id)

    first = await asyncio.to_thread(read)  # an unknown order is a normal 404

    async def statuses() -> AsyncIterator[dict]:
        order, sent = first, 0
        while True:
            for event in order.events[sent:]:
                yield {"event": "status", "data": event.model_dump(mode="json")}
            sent = len(order.events)
            if order.status in ("DELIVERED", "CANCELLED"):
                return
            await asyncio.sleep(ORDER_POLL_SECONDS)
            order = await asyncio.to_thread(read)

    return event_stream(statuses())


@router.post("/orders/{order_id}/cancel")
def post_order_cancel(user_id: CurrentUser, order_id: UUID) -> OrderView:
    with transaction() as session:
        return cancel_order(session, user_id, order_id)
