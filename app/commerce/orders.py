import hashlib
import json
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import geo
from app.commerce.cart import (
    cart_eta,
    cart_lines,
    cart_total,
    check_new_limit,
    check_policy,
    check_restaurant,
    clear_cart,
    lock_cart,
)
from app.commerce.schemas import (
    Line,
    OrderEventView,
    OrderPreview,
    OrderView,
    PlaceOrderResult,
)
from app.commerce.search import allergen_warnings, load_fresh, load_restaurant, load_user
from app.config import settings
from app.errors import CommerceError
from app.models import Cart, Confirmation, Dish, Order, OrderEvent, OrderItem, Restaurant, User
from app.policy import second_confirmation_reasons

CONFIRMATION_LIFETIME = timedelta(minutes=10)
CANCELLABLE = ("PLACED", "ACCEPTED")


def _delivery_address(user: User) -> str:
    return user.address or f"{geo.normalize_city(user.city)} city centre (default)"


def _snapshot(user: User, cart: Cart, lines: list[Line], max_total: int | None) -> dict:
    """Everything the user agrees to. Any difference means the confirmation is stale."""
    return {
        "restaurant_id": cart.restaurant_id,
        "items": [
            {"dish_id": line.dish_id, "quantity": line.quantity, "unit_price": line.unit_price}
            for line in lines
        ],
        "total": cart_total(lines),
        "max_total": max_total,
        "delivery_address": _delivery_address(user),
        "delivery_location": list(geo.user_location(user.city, user.lat, user.lng)),
    }


def _hash(snapshot: dict) -> str:
    return hashlib.sha256(json.dumps(snapshot, sort_keys=True).encode()).hexdigest()


def _check_order(
    session: Session, user: User, cart: Cart | None, lines: list[Line], max_total: int | None
) -> Restaurant:
    """Every rule an order must pass, at preview and again when it is placed."""
    if not lines:
        raise CommerceError("CART_EMPTY", "Your cart is empty.")
    restaurant = load_restaurant(session, cart.restaurant_id)
    check_restaurant(user, restaurant)
    dishes = session.scalars(
        select(Dish)
        .where(Dish.id.in_([line.dish_id for line in lines]))
        .order_by(Dish.id)
        .execution_options(populate_existing=True)
    ).all()
    check_policy(user, dishes, cart_total(lines), max_total)
    return restaurant


def _add_confirmation(
    session: Session, user_id: UUID, snapshot: dict, stage: int, now: datetime
) -> Confirmation:
    """Issue a confirmation. The caller holds the cart lock, so only the newest is ever valid."""
    session.execute(
        update(Confirmation)
        .where(Confirmation.user_id == user_id, Confirmation.used_at.is_(None))
        .values(used_at=now)
    )
    confirmation = Confirmation(
        id=secrets.token_urlsafe(24),
        user_id=user_id,
        cart_hash=_hash(snapshot),
        cart_snapshot=snapshot,
        total=snapshot["total"],
        stage=stage,
        created_at=now,
        expires_at=now + CONFIRMATION_LIFETIME,
    )
    session.add(confirmation)
    session.flush()
    return confirmation


def _order_view(session: Session, order: Order) -> OrderView:
    items = session.execute(
        select(OrderItem, Dish.veg_type)
        .join(Dish, Dish.id == OrderItem.dish_id)
        .where(OrderItem.order_id == order.id)
        .order_by(OrderItem.id)
    )
    events = session.scalars(
        select(OrderEvent).where(OrderEvent.order_id == order.id).order_by(OrderEvent.id)
    )
    return OrderView(
        id=order.id,
        restaurant_id=order.restaurant_id,
        restaurant_name=load_restaurant(session, order.restaurant_id).name,
        status=order.status,
        items=[
            Line(
                dish_id=item.dish_id,
                name=item.dish_name,
                veg_type=veg_type,
                unit_price=item.unit_price,
                quantity=item.quantity,
                line_total=item.unit_price * item.quantity,
            )
            for item, veg_type in items
        ],
        total=order.total,
        delivery_address=order.delivery_address,
        eta_minutes=order.eta_minutes,
        placed_at=order.placed_at,
        events=[OrderEventView.model_validate(event) for event in events],
    )


def preview_order(
    session: Session, user_id: UUID, max_total: int | None = None, now: datetime | None = None
) -> OrderPreview:
    """Check the cart and issue a confirmation id. A max_total given here is kept on the cart."""
    now = now or datetime.now(UTC)
    check_new_limit(max_total)
    cart = lock_cart(session, user_id)
    user = load_user(session, user_id)
    lines = cart_lines(session, cart) if cart else []
    if max_total is None and cart:
        max_total = cart.max_total
    restaurant = _check_order(session, user, cart, lines, max_total)

    cart.max_total = max_total
    snapshot = _snapshot(user, cart, lines, max_total)
    confirmation = _add_confirmation(session, user_id, snapshot, stage=1, now=now)
    return OrderPreview(
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        items=lines,
        total=confirmation.total,
        eta_minutes=cart_eta(session, user, restaurant, lines),
        delivery_address=snapshot["delivery_address"],
        max_total=max_total,
        confirmation_id=confirmation.id,
        expires_at=confirmation.expires_at,
        second_confirmation_reasons=second_confirmation_reasons(
            confirmation.total, user.default_budget
        ),
        allergen_warnings=allergen_warnings(user),
    )


def place_order(
    session: Session, user_id: UUID, confirmation_id: str, now: datetime | None = None
) -> PlaceOrderResult:
    """Place the order the user confirmed, or ask for a second confirmation."""
    now = now or datetime.now(UTC)
    # Always the cart first, then the confirmation, so two calls cannot deadlock.
    cart = lock_cart(session, user_id)
    confirmation = load_fresh(
        session,
        select(Confirmation)
        .where(Confirmation.id == confirmation_id, Confirmation.user_id == user_id)
        .with_for_update(),
    )
    user = load_user(session, user_id)
    if cart is None or confirmation is None:
        raise CommerceError("CONFIRMATION_NOT_FOUND", "We could not find that confirmation.")
    if confirmation.used_at is not None:
        raise CommerceError(
            "CONFIRMATION_USED", "That confirmation was already used or replaced by a newer one."
        )
    if now >= confirmation.expires_at:
        raise CommerceError(
            "CONFIRMATION_EXPIRED", "That confirmation has expired. Please review your order again."
        )
    lines = cart_lines(session, cart)
    snapshot = _snapshot(user, cart, lines, cart.max_total)
    if _hash(snapshot) != confirmation.cart_hash:
        raise CommerceError(
            "CART_CHANGED",
            "Your cart, prices or delivery details changed. Please review your order again.",
        )
    restaurant = _check_order(session, user, cart, lines, cart.max_total)
    total = confirmation.total

    confirmation.used_at = now
    reasons = second_confirmation_reasons(total, user.default_budget)
    if confirmation.stage == 1 and reasons:
        second = _add_confirmation(session, user_id, snapshot, stage=2, now=now)
        return PlaceOrderResult(
            status="NEEDS_SECOND_CONFIRMATION",
            total=total,
            confirmation_id=second.id,
            expires_at=second.expires_at,
            reasons=reasons,
        )

    order = Order(
        id=uuid4(),
        user_id=user_id,
        restaurant_id=restaurant.id,
        confirmation_id=confirmation.id,
        total=total,
        status="PLACED",
        delivery_address=snapshot["delivery_address"],
        eta_minutes=cart_eta(session, user, restaurant, lines),
        placed_at=now,
        next_transition_at=now + timedelta(seconds=settings.sim_step_seconds),
    )
    session.add(order)
    session.flush()
    session.add_all(
        OrderItem(
            order_id=order.id,
            dish_id=line.dish_id,
            dish_name=line.name,
            unit_price=line.unit_price,
            quantity=line.quantity,
        )
        for line in lines
    )
    session.add(OrderEvent(order_id=order.id, status="PLACED", created_at=now))
    clear_cart(session, cart)
    session.flush()
    return PlaceOrderResult(status="PLACED", total=total, order=_order_view(session, order))


def track_order(session: Session, user_id: UUID, order_id: UUID | None = None) -> OrderView:
    """The given order, or the user's latest one."""
    orders = select(Order).where(Order.user_id == user_id)
    if order_id is not None:
        orders = orders.where(Order.id == order_id)
    order = load_fresh(session, orders.order_by(Order.placed_at.desc(), Order.id).limit(1))
    if order is None:
        raise CommerceError("ORDER_NOT_FOUND", "We could not find that order.")
    return _order_view(session, order)


def cancel_order(
    session: Session, user_id: UUID, order_id: UUID, now: datetime | None = None
) -> OrderView:
    order = load_fresh(
        session,
        select(Order).where(Order.id == order_id, Order.user_id == user_id).with_for_update(),
    )
    if order is None:
        raise CommerceError("ORDER_NOT_FOUND", "We could not find that order.")
    if order.status not in CANCELLABLE:
        raise CommerceError(
            "CANNOT_CANCEL",
            "This order can no longer be cancelled.",
            {"status": order.status},
        )
    order.status = "CANCELLED"
    order.next_transition_at = None
    session.add(
        OrderEvent(order_id=order.id, status="CANCELLED", created_at=now or datetime.now(UTC))
    )
    session.flush()
    return _order_view(session, order)
