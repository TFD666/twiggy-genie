"""Finding food, plus the user and dish lookups that cart and orders share."""

import re
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.orm import Session

from app import geo
from app.commerce.schemas import (
    DishSummary,
    FoundDish,
    FoundRestaurant,
    HiddenCounts,
    MatchedOn,
    Menu,
    RestaurantSummary,
    SearchResult,
)
from app.errors import CommerceError
from app.models import Dish, Restaurant, User
from app.policy import (
    DishFacts,
    Profile,
    Violation,
    check_dish,
    check_max_total,
    singular,
    untracked_allergens,
)

DISHES_PER_RESTAURANT = 5
NOTHING_MATCHED = (
    "Nothing matched. Try again with only the food name, such as paneer, or without a query."
)
VEG_ONLY = Profile(diet="veg", allergens=frozenset(), default_budget=None)


def load_fresh(session: Session, statement: Select):
    """One row or None, re-read from the database even if the session already has it."""
    return session.scalars(statement.execution_options(populate_existing=True)).one_or_none()


def load_user(session: Session, user_id: UUID) -> User:
    user = load_fresh(session, select(User).where(User.id == user_id))
    if user is None:
        raise CommerceError("USER_NOT_FOUND", "We could not find your account.")
    return user


def load_restaurant(session: Session, restaurant_id: str) -> Restaurant:
    restaurant = load_fresh(session, select(Restaurant).where(Restaurant.id == restaurant_id))
    if restaurant is None:
        raise CommerceError("RESTAURANT_NOT_FOUND", "We could not find that restaurant.")
    return restaurant


def dish_facts(dish: Dish) -> DishFacts:
    return DishFacts(dish.veg_type, dish.jain_friendly, frozenset(dish.allergens))


def dish_violations(user: User, dish: Dish) -> list[Violation]:
    profile = Profile(user.diet, frozenset(user.allergens), user.default_budget)
    return check_dish(profile, dish_facts(dish))


def allergen_warnings(user: User) -> list[str]:
    return [
        f"Our dish data does not list {allergen.replace('_', ' ')}, so we cannot check for it."
        for allergen in sorted(untracked_allergens(user.allergens))
    ]


def distance_to(user: User, restaurant: Restaurant) -> float:
    home = geo.user_location(user.city, user.lat, user.lng)
    return geo.distance_km(home, (restaurant.lat, restaurant.lng))


def _words(text: str) -> set[str]:
    # "brownies" becomes "browny", so "brownie" has to as well.
    return {
        re.sub("ie$", "y", singular(word)) for word in re.findall(r"[^\W_]+", text.lower())
    }


def match_query(query: str, dish: Dish, restaurant: Restaurant) -> MatchedOn | None:
    """How a dish matches a query, or None when it does not."""
    wanted = _words(query)
    if wanted <= _words(dish.name) | _words(restaurant.cuisine):
        return "FOOD"
    if wanted <= _words(restaurant.name):
        return "RESTAURANT_NAME"
    return None


def _count_hidden(hidden: HiddenCounts, violations: list[Violation]) -> None:
    codes = {violation.code for violation in violations}
    hidden.diet += "DIET" in codes
    hidden.allergen += "ALLERGEN" in codes


def _best_first(found: FoundDish | FoundRestaurant, matched_on: MatchedOn | None) -> tuple:
    return matched_on == "RESTAURANT_NAME", -found.rating, found.eta_minutes, found.id


def search_restaurants(
    session: Session,
    user_id: UUID,
    query: str | None = None,
    cuisine: str | None = None,
    veg_only: bool = False,
    max_price: int | None = None,
    min_rating: float | None = None,
    max_eta_minutes: int | None = None,
    min_spice: int | None = None,
    max_spice: int | None = None,
    limit: int = 10,
) -> SearchResult:
    if limit < 1:
        raise CommerceError("INVALID_LIMIT", "Ask for at least one restaurant.")
    user = load_user(session, user_id)
    city = geo.normalize_city(user.city)
    has_query = bool(query and _words(query))
    removed = HiddenCounts()
    matching_dishes = 0
    found = []

    restaurants = select(Restaurant).where(Restaurant.city == city)
    if min_rating is not None:
        restaurants = restaurants.where(Restaurant.rating >= min_rating)
    menus: dict[str, list[Dish]] = {}
    for dish in session.scalars(select(Dish).join(Restaurant).where(Restaurant.city == city)):
        menus.setdefault(dish.restaurant_id, []).append(dish)

    for restaurant in session.scalars(restaurants):
        if cuisine and _words(cuisine) != _words(restaurant.cuisine):
            continue
        km = distance_to(user, restaurant)
        dishes = []
        for dish in menus.get(restaurant.id, []):
            eta = geo.eta_minutes(dish.prep_minutes, km)
            matched_on = match_query(query, dish, restaurant) if has_query else None
            if (
                (has_query and matched_on is None)
                or (veg_only and check_dish(VEG_ONLY, dish_facts(dish)))
                or check_max_total(dish.price, max_price)
                or (max_eta_minutes is not None and eta > max_eta_minutes)
                or (min_spice is not None and dish.spice_level < min_spice)
                or (max_spice is not None and dish.spice_level > max_spice)
            ):
                continue
            violations = dish_violations(user, dish)
            _count_hidden(removed, violations)
            removed.closed += not restaurant.is_open
            if restaurant.is_open and not violations:
                summary = DishSummary.model_validate(dish).model_dump()
                dishes.append(FoundDish(**summary, eta_minutes=eta, matched_on=matched_on))
        if dishes:
            matching_dishes += len(dishes)
            dishes.sort(key=lambda dish: _best_first(dish, dish.matched_on))
            shown = dishes[:DISHES_PER_RESTAURANT]
            found.append(
                FoundRestaurant(
                    **RestaurantSummary.model_validate(restaurant).model_dump(),
                    eta_minutes=min(dish.eta_minutes for dish in shown),
                    dishes=shown,
                )
            )

    # The first dish is the best match, so it decides where its restaurant goes.
    found.sort(key=lambda restaurant: _best_first(restaurant, restaurant.dishes[0].matched_on))
    nothing_matched = has_query and not found and removed == HiddenCounts()

    def can_serve(restaurant: Restaurant) -> bool:
        return any(
            not dish_violations(user, dish)
            and not (veg_only and check_dish(VEG_ONLY, dish_facts(dish)))
            for dish in menus.get(restaurant.id, [])
        )

    available_cuisines = None
    if not found:
        still_open = select(Restaurant).where(Restaurant.city == city, Restaurant.is_open)
        available_cuisines = sorted({r.cuisine for r in session.scalars(still_open) if can_serve(r)})
    return SearchResult(
        city=city,
        restaurants=found[:limit],
        matching_dishes=matching_dishes,
        removed=removed,
        allergen_warnings=allergen_warnings(user),
        hint=NOTHING_MATCHED if nothing_matched else None,
        available_cuisines=available_cuisines,
    )


def get_menu(session: Session, user_id: UUID, restaurant_id: str) -> Menu:
    """Safe dishes only. A closed restaurant can still be viewed, with is_open false."""
    user = load_user(session, user_id)
    restaurant = load_restaurant(session, restaurant_id)
    hidden = HiddenCounts()
    dishes = []
    for dish in session.scalars(
        select(Dish).where(Dish.restaurant_id == restaurant_id).order_by(Dish.rating.desc(), Dish.id)
    ):
        violations = dish_violations(user, dish)
        _count_hidden(hidden, violations)
        if not violations:
            dishes.append(DishSummary.model_validate(dish))
    return Menu(
        restaurant=RestaurantSummary.model_validate(restaurant),
        dishes=dishes,
        hidden=hidden,
        allergen_warnings=allergen_warnings(user),
    )
