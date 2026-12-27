from typing import Literal
from uuid import UUID

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from app import geo
from app.commerce.schemas import CartView, Line
from app.commerce.search import (
    allergen_warnings,
    dish_violations,
    distance_to,
    load_fresh,
    load_restaurant,
    load_user,
)
from app.errors import CommerceError
from app.models import Cart, CartItem, Dish, Restaurant, User
from app.policy import Violation, check_max_total

MAX_QUANTITY = 50


# Shared with orders.py


def lock_cart(session: Session, user_id: UUID) -> Cart | None:
    """Lock the user's cart row until the transaction ends."""
    return load_fresh(session, select(Cart).where(Cart.user_id == user_id).with_for_update())


def cart_lines(session: Session, cart: Cart) -> list[Line]:
    """The cart's dishes at their current prices."""
    rows = session.execute(
        select(Dish.id, Dish.name, Dish.veg_type, Dish.price, CartItem.quantity)
        .join(CartItem, CartItem.dish_id == Dish.id)
        .where(CartItem.cart_id == cart.id)
        .order_by(Dish.id)
    )
    return [
        Line(
            dish_id=id,
            name=name,
            veg_type=veg_type,
            unit_price=price,
            quantity=quantity,
            line_total=price * quantity,
        )
        for id, name, veg_type, price, quantity in rows
    ]


def cart_total(lines: list[Line]) -> int:
    return sum(line.line_total for line in lines)


def cart_eta(session: Session, user: User, restaurant: Restaurant, lines: list[Line]) -> int:
    dish_ids = [line.dish_id for line in lines]
    longest_prep = session.scalar(select(func.max(Dish.prep_minutes)).where(Dish.id.in_(dish_ids)))
    return geo.eta_minutes(longest_prep, distance_to(user, restaurant))


def clear_cart(session: Session, cart: Cart) -> None:
    session.execute(delete(CartItem).where(CartItem.cart_id == cart.id))
    cart.restaurant_id = None
    cart.max_total = None
    cart.updated_at = func.now()


def check_new_limit(max_total: int | None) -> None:
    if max_total is not None and max_total < 1:
        raise CommerceError("INVALID_MAX_TOTAL", "The spending limit must be at least ₹1.")


def check_restaurant(user: User, restaurant: Restaurant) -> None:
    details = {"restaurant_id": restaurant.id}
    if not restaurant.is_open:
        raise CommerceError("RESTAURANT_CLOSED", f"{restaurant.name} is closed right now.", details)
    if restaurant.city != geo.normalize_city(user.city):
        raise CommerceError(
            "OUTSIDE_CITY", f"{restaurant.name} does not deliver in your city.", details
        )


def check_policy(user: User, dishes: list[Dish], total: int, max_total: int | None) -> None:
    """Raise one error listing every broken policy rule."""
    found: list[tuple[Dish | None, Violation]] = [
        (dish, violation) for dish in dishes for violation in dish_violations(user, dish)
    ]
    over_limit = check_max_total(total, max_total)
    if over_limit:
        found.append((None, over_limit))
    if found:
        violations = [
            {
                "code": violation.code,
                "message": f"{dish.name}: {violation.message}" if dish else violation.message,
                "dish_id": dish.id if dish else None,
            }
            for dish, violation in found
        ]
        message = " ".join(violation["message"] for violation in violations)
        raise CommerceError("POLICY_VIOLATION", message, {"violations": violations})


# Service functions


def view_cart(session: Session, user_id: UUID) -> CartView:
    user = load_user(session, user_id)
    warnings = allergen_warnings(user)
    cart = load_fresh(session, select(Cart).where(Cart.user_id == user_id))
    lines = cart_lines(session, cart) if cart else []
    if not lines:
        return CartView(allergen_warnings=warnings)
    restaurant = load_restaurant(session, cart.restaurant_id)
    # The profile can change after a dish was added, so say which ones do not fit any more.
    for line in lines:
        messages = [violation.message for violation in dish_violations(user, session.get_one(Dish, line.dish_id))]
        if restaurant.city != geo.normalize_city(user.city):
            messages.append(f"{restaurant.name} does not deliver in your city.")
        line.problem = " ".join(messages) or None
    return CartView(
        restaurant_id=restaurant.id,
        restaurant_name=restaurant.name,
        is_open=restaurant.is_open,
        items=lines,
        total=cart_total(lines),
        eta_minutes=cart_eta(session, user, restaurant, lines),
        max_total=cart.max_total,
        allergen_warnings=warnings,
    )


def add_to_cart(
    session: Session,
    user_id: UUID,
    dish_id: str,
    quantity: int = 1,
    mode: Literal["add", "set"] = "add",
    max_total: int | None = None,
    replace_cart: bool = False,
    restaurant_id: str | None = None,
) -> CartView:
    """Add to or set a dish's quantity. Setting 0 removes it.

    restaurant_id is an optional check that the dish belongs to the restaurant the caller means.
    """
    user = load_user(session, user_id)
    if mode not in ("add", "set"):
        raise CommerceError("INVALID_MODE", "The mode must be add or set.")
    if quantity < (1 if mode == "add" else 0):
        raise CommerceError("INVALID_QUANTITY", "The quantity must be at least 1, or set to 0 to remove.")
    check_new_limit(max_total)
    dish = load_fresh(session, select(Dish).where(Dish.id == dish_id))
    if dish is None:
        raise CommerceError("DISH_NOT_FOUND", "We could not find that dish.")
    if restaurant_id is not None and restaurant_id != dish.restaurant_id:
        raise CommerceError("DISH_NOT_IN_RESTAURANT", "That dish is not from that restaurant.")

    # The savepoint makes a refusal undo everything, even if the caller commits.
    with session.begin_nested():
        # Two first calls at once: the second waits here, then finds the first one's cart.
        session.execute(
            insert(Cart).values(user_id=user_id).on_conflict_do_nothing(index_elements=["user_id"])
        )
        cart = lock_cart(session, user_id)
        lines = {line.dish_id: line for line in cart_lines(session, cart)}
        current = lines[dish_id].quantity if dish_id in lines else 0
        new_quantity = quantity if mode == "set" else current + quantity

        # Lowering or removing is always allowed, so it skips every check.
        if new_quantity > 0 and new_quantity >= current:
            if new_quantity > MAX_QUANTITY:
                raise CommerceError(
                    "QUANTITY_LIMIT", f"You can order at most {MAX_QUANTITY} of one dish."
                )
            check_restaurant(user, load_restaurant(session, dish.restaurant_id))
            if cart.restaurant_id not in (None, dish.restaurant_id):
                if not replace_cart:
                    other = load_restaurant(session, cart.restaurant_id)
                    raise CommerceError(
                        "DIFFERENT_RESTAURANT",
                        f"Your cart has dishes from {other.name}. "
                        "Replace the cart to order from another restaurant.",
                        {"restaurant_id": other.id},
                    )
                clear_cart(session, cart)
                lines = {}
            lines.pop(dish_id, None)
            total = cart_total(list(lines.values())) + new_quantity * dish.price
            limit = max_total if max_total is not None else cart.max_total
            check_policy(user, [dish], total, limit)
            cart.restaurant_id = dish.restaurant_id

        if new_quantity == 0:
            session.execute(
                delete(CartItem).where(CartItem.cart_id == cart.id, CartItem.dish_id == dish_id)
            )
        else:
            session.execute(
                insert(CartItem)
                .values(cart_id=cart.id, dish_id=dish_id, quantity=new_quantity)
                .on_conflict_do_update(
                    index_elements=["cart_id", "dish_id"], set_={"quantity": new_quantity}
                )
            )
        if max_total is not None:
            cart.max_total = max_total
        cart.updated_at = func.now()
        if not cart_lines(session, cart):
            clear_cart(session, cart)
    return view_cart(session, user_id)
