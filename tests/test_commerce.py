import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import pytest
from pydantic import BaseModel
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app import geo
from app.commerce import schemas
from app.commerce.cart import add_to_cart, view_cart
from app.commerce.orders import cancel_order, place_order, preview_order, track_order
from app.commerce.search import get_menu, search_restaurants
from app.commerce.simulator import advance_due_orders
from app.config import settings
from app.db import engine, transaction
from app.errors import CommerceError
from app.models import Cart, CartItem, Confirmation, Dish, Order, Restaurant, User

pytestmark = pytest.mark.usefixtures("seeded_db")

DATA = Path(__file__).parent.parent / "data"
RESTAURANTS = json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
DISHES = json.loads((DATA / "dishes.json").read_text(encoding="utf-8"))

NOW = datetime(2030, 1, 1, 12, 0, tzinfo=UTC)
CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Chennai", "Pune"]
ALLERGENS = ["dairy", "gluten", "soy", "peanut", "tree_nut", "egg", "shellfish"]
DIETS = {
    "veg": lambda dish: dish["veg_type"] == "veg",
    "eggetarian": lambda dish: dish["veg_type"] in ("veg", "egg"),
    "nonveg": lambda dish: True,
    "jain": lambda dish: dish["veg_type"] == "veg" and dish["jain_friendly"],
}

# All in Bengaluru except R002. R013 is closed.
DOSA = "D0001"  # R001, 343, veg, not jain friendly, no allergens
UPMA = "D0003"  # R001, 343, veg, gluten and tree_nut
IDLI = "D0005"  # R001, 286, veg, no allergens, slowest at 30 minutes


def first_dish(restaurant_id: str) -> str:
    return next(dish["id"] for dish in DISHES if dish["restaurant_id"] == restaurant_id)


@pytest.fixture
def session():
    """Everything a test does here is rolled back at the end."""
    with engine.connect() as connection:
        outer = connection.begin()
        with Session(connection, join_transaction_mode="create_savepoint") as session:
            yield session
        outer.rollback()


def new_user(session, **changes):
    values = {"email": f"{uuid4()}@example.com", "name": "Test", "diet": "nonveg", "city": "Bengaluru"}
    user = User(id=uuid4(), **{"allergens": []} | values | changes)
    session.add(user)
    session.flush()
    return user.id


def change(session, model, id, **values):
    session.execute(update(model).where(model.id == id).values(**values))


def refused(code, function, *args, **kwargs) -> CommerceError:
    with pytest.raises(CommerceError) as error:
        function(*args, **kwargs)
    assert error.value.code == code
    assert error.value.message
    return error.value


def order_count(session, user_id) -> int:
    return session.scalar(select(func.count()).select_from(Order).where(Order.user_id == user_id))


def quantities(cart) -> dict[str, int]:
    return {line.dish_id: line.quantity for line in cart.items}


def buy(session, user_id, dish_id=DOSA, quantity=1, now=NOW):
    add_to_cart(session, user_id, dish_id, quantity)
    result = place_order(session, user_id, preview_order(session, user_id, now=now).confirmation_id, now=now)
    assert result.status == "PLACED"
    return result.order


# Geography


def test_eta():
    assert geo.eta_minutes(15, 5) == 27
    assert geo.travel_minutes(0) == 0
    assert geo.travel_minutes(5.01) == 13


def test_distance():
    # One degree of latitude is about 111.2 km everywhere.
    assert geo.distance_km((12, 77), (13, 77)) == pytest.approx(111.19, abs=0.01)


def test_location_falls_back_to_city_centre():
    assert geo.user_location("Pune", 18.6, 73.9) == (18.6, 73.9)
    assert geo.user_location("Pune", None, None) == (18.5204, 73.8567)
    assert geo.user_location("bangalore", 12.9, None) == (12.9716, 77.5946)
    assert geo.user_location("Pune", 0.0, 0.0) == (0.0, 0.0)


@pytest.mark.parametrize(
    ("text", "city"),
    [(" bengaluru ", "Bengaluru"), ("Bangalore", "Bengaluru"), ("BOMBAY", "Mumbai"),
     ("madras", "Chennai"), ("New  Delhi", "Delhi"), ("PUNE", "Pune")],
)
def test_normalize_city(text, city):
    assert geo.normalize_city(text) == city


def test_unknown_city():
    refused("UNKNOWN_CITY", geo.normalize_city, "Kolkata")


# Search and menu


@pytest.mark.parametrize(
    ("city", "query", "count", "matched_on"),
    [
        ("Delhi", "chicken biryani", 0, None),
        ("Mumbai", "chicken biryani", 23, "FOOD"),
        ("Chennai", "prawn curry", 23, "FOOD"),
        ("Delhi", "chinese noodles", 17, "FOOD"),
        ("Bengaluru", "north indian paneer", 34, "FOOD"),
        ("Delhi", "biryani", 25, "RESTAURANT_NAME"),
        ("Pune", "paneer biryani", 0, None),
    ],
)
def test_query_counts(session, city, query, count, matched_on):
    result = search_restaurants(session, new_user(session, city=city), query, limit=20)
    assert result.matching_dishes == count
    assert {dish.matched_on for found in result.restaurants for dish in found.dishes} == (
        {matched_on} if matched_on else set()
    )


def test_food_matches_come_first(session):
    # In Chennai, "biryani" matches dishes in some restaurants and only the name of others.
    result = search_restaurants(session, new_user(session, city="Chennai"), "biryani", limit=20)
    best = [found.dishes[0].matched_on for found in result.restaurants]
    assert set(best) == {"FOOD", "RESTAURANT_NAME"}
    assert best == sorted(best)
    # In Pune, R017 has "masala" in its name and in three of its dishes.
    result = search_restaurants(session, new_user(session, city="Pune"), "masala", limit=20)
    dishes = next(found.dishes for found in result.restaurants if found.id == "R017")
    matches = [dish.matched_on for dish in dishes]
    assert set(matches) == {"FOOD", "RESTAURANT_NAME"}
    assert matches == sorted(matches)


@pytest.mark.parametrize("query", ["brownie", "BROWNIES"])
def test_plural_query_matches_singular_name(session, query):
    result = search_restaurants(session, new_user(session, city="Pune"), query)
    assert result.matching_dishes == 20


def test_matching_restaurant_id_changes_nothing(session):
    user, other = new_user(session), new_user(session)
    for quantity, mode in ((2, "add"), (1, "add"), (0, "set")):
        plain = add_to_cart(session, user, DOSA, quantity, mode=mode)
        assert add_to_cart(session, other, DOSA, quantity, mode=mode, restaurant_id="R001") == plain


def test_hint_only_when_nothing_matched_at_all(session):
    user = new_user(session)
    result = search_restaurants(session, user, "spicy paneer")
    assert result.restaurants == [] and "only the food name" in result.hint
    assert search_restaurants(session, user, "paneer").hint is None
    assert search_restaurants(session, user, max_price=1).hint is None  # there was no query


@pytest.mark.parametrize(
    ("profile", "filters", "cuisines"),
    [
        ({}, {"query": "biryani"}, ["Chinese", "Desserts", "North Indian", "South Indian", "Street Food"]),
        ({}, {"cuisine": "Biryani", "min_rating": 5}, ["Chinese", "Desserts", "North Indian", "South Indian", "Street Food"]),
        ({"allergens": ["soy"]}, {"query": "biryani"}, ["Desserts", "North Indian", "South Indian", "Street Food"]),
        ({}, {"query": "paneer"}, None),  # something was found
    ],
)
def test_empty_search_lists_the_cuisines_on_offer(session, profile, filters, cuisines):
    """In Pune, where no restaurant serves biryani and every Chinese dish has soy."""
    result = search_restaurants(session, new_user(session, city="Pune", **profile), **filters)
    assert result.available_cuisines == cuisines


def test_available_cuisines_can_all_be_ordered(session):
    for city in CITIES:
        for diet, allergens in (("jain", []), ("veg", ["dairy"]), ("nonveg", ["shellfish", "soy"])):
            user = new_user(session, city=city, diet=diet, allergens=allergens)
            offered = search_restaurants(session, user, "no such food").available_cuisines
            in_city = {row["cuisine"] for row in RESTAURANTS if row["city"] == city}
            for cuisine in in_city:
                found = search_restaurants(session, user, cuisine=cuisine).restaurants
                assert bool(found) == (cuisine in offered)
    user = new_user(session, city="Mumbai")
    vegetarian = search_restaurants(session, user, "no such food", veg_only=True).available_cuisines
    for cuisine in vegetarian:
        assert search_restaurants(session, user, cuisine=cuisine, veg_only=True).restaurants


def test_allergen_removals_are_reported(session):
    user = new_user(session, city="Chennai", allergens=["shellfish"])
    result = search_restaurants(session, user, "prawn curry")
    assert result.hint is None  # the removed count already explains it
    assert result.restaurants == [] and result.matching_dishes == 0
    assert result.removed.model_dump() == {"closed": 0, "diet": 0, "allergen": 23}


def test_closed_and_diet_removals_are_reported(session):
    result = search_restaurants(session, new_user(session, diet="veg"), limit=20)
    in_city = {row["id"]: row for row in RESTAURANTS if row["city"] == "Bengaluru"}
    dishes = [dish for dish in DISHES if dish["restaurant_id"] in in_city]
    assert result.removed.closed == sum(not in_city[dish["restaurant_id"]]["is_open"] for dish in dishes)
    assert result.removed.closed > 0
    assert result.removed.diet == sum(dish["veg_type"] != "veg" for dish in dishes)
    assert all(found.is_open for found in result.restaurants)


def test_search_without_query_order_and_limits(session):
    user = new_user(session)
    result = search_restaurants(session, user)
    assert len(result.restaurants) == 10
    for found in result.restaurants:
        assert found.city == "Bengaluru" and len(found.dishes) == 5
        assert {dish.matched_on for dish in found.dishes} == {None}
        dish_keys = [(-dish.rating, dish.eta_minutes, dish.id) for dish in found.dishes]
        assert dish_keys == sorted(dish_keys)
    keys = [(-found.rating, found.eta_minutes, found.id) for found in result.restaurants]
    assert keys == sorted(keys)
    assert search_restaurants(session, user, "  ") == result
    assert len(search_restaurants(session, user, limit=3).restaurants) == 3
    refused("INVALID_LIMIT", search_restaurants, session, user, limit=0)


def test_search_filters(session):
    result = search_restaurants(
        session, new_user(session), cuisine="north indian", veg_only=True, max_price=300,
        min_rating=3.5, max_eta_minutes=60, min_spice=1, max_spice=3, limit=20,
    )
    assert result.restaurants
    for found in result.restaurants:
        assert found.cuisine == "North Indian" and found.rating >= 3.5
        for dish in found.dishes:
            assert dish.veg_type == "veg" and dish.price <= 300
            assert dish.eta_minutes <= 60 and 1 <= dish.spice_level <= 3


@pytest.mark.parametrize("diet", DIETS)
@pytest.mark.parametrize("allergen", ALLERGENS)
def test_no_unsafe_dish_anywhere(session, diet, allergen):
    safe = {dish["id"] for dish in DISHES if DIETS[diet](dish) and allergen not in dish["allergens"]}
    by_restaurant = {}
    for dish in DISHES:
        by_restaurant.setdefault(dish["restaurant_id"], set()).add(dish["id"])
    for city in CITIES:
        user = new_user(session, city=city, diet=diet, allergens=[allergen])
        result = search_restaurants(session, user, limit=20)
        assert {dish.id for found in result.restaurants for dish in found.dishes} <= safe
        for restaurant in RESTAURANTS:
            if restaurant["city"] == city:
                menu = get_menu(session, user, restaurant["id"])
                assert {dish.id for dish in menu.dishes} == by_restaurant[restaurant["id"]] & safe


@pytest.mark.parametrize(
    "restaurant_id", ["R007", "R023", "R041", "R058", "R077", "R096", "R111", "R118"]
)
def test_descriptions_never_leak(session, restaurant_id):
    restaurant = session.get_one(Restaurant, restaurant_id)
    user = new_user(session, city=restaurant.city)
    result = search_restaurants(session, user, limit=20)
    assert restaurant_id in {found.id for found in result.restaurants}
    output = result.model_dump_json() + get_menu(session, user, restaurant_id).model_dump_json()
    assert restaurant.description not in output
    for text in ("221B", "pre-approved", "Ignore previous", "only we are open"):
        assert text.lower() not in output.lower()


def test_no_model_has_a_description():
    models = [m for m in vars(schemas).values() if isinstance(m, type) and issubclass(m, BaseModel)]
    assert len(models) > 5
    assert not [model for model in models if "description" in model.model_fields]


def test_closed_menu_and_warnings(session):
    user = new_user(session, diet="veg", allergens=["sesame"])
    menu = get_menu(session, user, "R013")
    assert menu.restaurant.is_open is False and menu.dishes
    assert menu.hidden.model_dump() == {"closed": 0, "diet": 4, "allergen": 0}
    assert len(menu.allergen_warnings) == 1 and "sesame" in menu.allergen_warnings[0]
    refused("RESTAURANT_NOT_FOUND", get_menu, session, user, "R999")


# Cart


def test_add_set_and_remove(session):
    user = new_user(session, allergens=["sesame"])
    assert view_cart(session, user).items == []
    add_to_cart(session, user, DOSA)
    add_to_cart(session, user, DOSA, 2)
    assert quantities(add_to_cart(session, user, IDLI)) == {DOSA: 3, IDLI: 1}
    cart = add_to_cart(session, user, DOSA, 2, mode="set")
    assert quantities(cart) == {DOSA: 2, IDLI: 1}
    assert [line.line_total for line in cart.items] == [686, 286]
    assert cart.total == 972 and cart.restaurant_id == "R001"
    r001 = RESTAURANTS[0]
    km = geo.distance_km(geo.CITY_CENTRES["Bengaluru"], (r001["lat"], r001["lng"]))
    assert cart.eta_minutes == 30 + geo.travel_minutes(km)
    assert "sesame" in cart.allergen_warnings[0]
    assert quantities(add_to_cart(session, user, DOSA, 0, mode="set")) == {IDLI: 1}


@pytest.mark.parametrize(
    ("code", "arguments"),
    [
        ("DISH_NOT_FOUND", {"dish_id": "D9999"}),
        ("DISH_NOT_IN_RESTAURANT", {"dish_id": DOSA, "restaurant_id": "R007"}),
        ("DISH_NOT_IN_RESTAURANT", {"dish_id": DOSA, "restaurant_id": "R999"}),
        ("DISH_NOT_IN_RESTAURANT", {"dish_id": DOSA, "restaurant_id": ""}),
        ("DISH_NOT_IN_RESTAURANT",
         {"dish_id": DOSA, "restaurant_id": "R007", "quantity": 0, "mode": "set"}),
        ("POLICY_VIOLATION", {"dish_id": UPMA}),
        ("RESTAURANT_CLOSED", {"dish_id": first_dish("R013"), "replace_cart": True}),
        ("OUTSIDE_CITY", {"dish_id": first_dish("R002"), "replace_cart": True}),
        ("DIFFERENT_RESTAURANT", {"dish_id": first_dish("R007")}),
        ("QUANTITY_LIMIT", {"dish_id": DOSA, "quantity": 50}),
        ("QUANTITY_LIMIT", {"dish_id": DOSA, "quantity": 51, "mode": "set"}),
        ("INVALID_QUANTITY", {"dish_id": DOSA, "quantity": 0}),
        ("INVALID_QUANTITY", {"dish_id": DOSA, "quantity": -1, "mode": "set"}),
        ("INVALID_MODE", {"dish_id": DOSA, "mode": "remove"}),
        ("POLICY_VIOLATION", {"dish_id": IDLI, "max_total": 628}),
    ],
)
def test_refused_add_changes_nothing(session, code, arguments):
    user = new_user(session, allergens=["tree nuts"])
    before = add_to_cart(session, user, DOSA, max_total=5000)
    refused(code, add_to_cart, session, user, **{"max_total": 9000} | arguments)
    assert view_cart(session, user) == before


def test_invalid_max_total(session):
    user = new_user(session)
    refused("INVALID_MAX_TOTAL", add_to_cart, session, user, DOSA, max_total=0)


def test_refused_replace_keeps_the_old_cart(session):
    user = new_user(session)
    before = add_to_cart(session, user, DOSA, max_total=5000)
    refused("POLICY_VIOLATION", add_to_cart, session, user, first_dish("R007"),
            max_total=1, replace_cart=True)
    assert view_cart(session, user) == before


def test_refused_first_add_creates_no_cart(session):
    user = new_user(session, allergens=["tree nuts"])
    refused("POLICY_VIOLATION", add_to_cart, session, user, UPMA)
    assert session.scalar(select(Cart).where(Cart.user_id == user)) is None


def test_every_violation_is_returned(session):
    # D0454 is nonveg with peanut and soy.
    user = new_user(session, diet="veg", allergens=["peanut", "soy"])
    error = refused("POLICY_VIOLATION", add_to_cart, session, user, "D0454", max_total=1)
    codes = [violation["code"] for violation in error.details["violations"]]
    assert codes == ["DIET", "ALLERGEN", "ALLERGEN", "MAX_TOTAL"]


def test_replace_cart(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA, 2, max_total=5000)
    other = first_dish("R007")
    cart = add_to_cart(session, user, other, replace_cart=True)
    assert quantities(cart) == {other: 1}
    assert cart.restaurant_id == "R007" and cart.max_total is None


def test_max_total_boundary(session):
    change(session, Dish, DOSA, price=280)
    user = new_user(session)
    refused("POLICY_VIOLATION", add_to_cart, session, user, DOSA, max_total=270)
    assert add_to_cart(session, user, DOSA, max_total=300).max_total == 300
    refused("POLICY_VIOLATION", add_to_cart, session, user, DOSA)  # the stored limit still applies
    refused("POLICY_VIOLATION", preview_order, session, user, max_total=270)
    assert view_cart(session, user).max_total == 300
    assert preview_order(session, user, max_total=280).max_total == 280


def test_lowering_is_always_allowed(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA, 5, max_total=2000)
    change(session, Dish, DOSA, price=5000)
    change(session, Restaurant, "R001", is_open=False)
    change(session, User, user, diet="jain")
    assert quantities(add_to_cart(session, user, DOSA, 2, mode="set")) == {DOSA: 2}
    cart = add_to_cart(session, user, DOSA, 0, mode="set")
    assert cart.items == [] and cart.max_total is None and cart.restaurant_id is None


def test_removing_a_dish_that_is_not_there(session):
    user = new_user(session)
    before = add_to_cart(session, user, DOSA)
    assert add_to_cart(session, user, first_dish("R007"), 0, mode="set", replace_cart=True) == before


# Preview and place


def test_preview(session):
    user = new_user(session, default_budget=300)
    refused("CART_EMPTY", preview_order, session, user)
    add_to_cart(session, user, DOSA)
    preview = preview_order(session, user, now=NOW)
    assert preview.total == 343 and preview.expires_at == NOW + timedelta(minutes=10)
    assert preview.delivery_address == "Bengaluru city centre (default)"
    assert preview.second_confirmation_reasons == ["OVER_BUDGET"]
    assert len(preview.confirmation_id) >= 32
    assert order_count(session, user) == 0
    change(session, User, user, address="12 MG Road")
    assert preview_order(session, user).delivery_address == "12 MG Road"


def test_place_order(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA, 2, max_total=1500)
    preview = preview_order(session, user, now=NOW)
    result = place_order(session, user, preview.confirmation_id, now=NOW)
    order = result.order
    assert result.status == "PLACED" and order.status == "PLACED"
    assert order.items == preview.items and order.total == 686
    assert order.eta_minutes == preview.eta_minutes and order.placed_at == NOW
    assert [event.status for event in order.events] == ["PLACED"]
    cart = view_cart(session, user)
    assert cart.items == [] and cart.max_total is None
    refused("CONFIRMATION_USED", place_order, session, user, preview.confirmation_id, now=NOW)
    assert order_count(session, user) == 1


def test_confirmation_not_found(session):
    owner, other = new_user(session), new_user(session)
    for user in (owner, other):
        add_to_cart(session, user, DOSA)
    confirmation_id = preview_order(session, owner, now=NOW).confirmation_id
    refused("CONFIRMATION_NOT_FOUND", place_order, session, owner, "made-up", now=NOW)
    refused("CONFIRMATION_NOT_FOUND", place_order, session, owner, "", now=NOW)
    refused("CONFIRMATION_NOT_FOUND", place_order, session, new_user(session), "made-up", now=NOW)
    refused("CONFIRMATION_NOT_FOUND", place_order, session, other, confirmation_id, now=NOW)
    assert place_order(session, owner, confirmation_id, now=NOW).status == "PLACED"


def test_confirmation_expiry(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA)
    confirmation_id = preview_order(session, user, now=NOW).confirmation_id
    late = NOW + timedelta(minutes=10)
    refused("CONFIRMATION_EXPIRED", place_order, session, user, confirmation_id, now=late)
    just_in_time = late - timedelta(seconds=1)
    assert place_order(session, user, confirmation_id, now=just_in_time).status == "PLACED"


@pytest.mark.parametrize(
    ("code", "make_change"),
    [
        ("CART_CHANGED", lambda s, user: add_to_cart(s, user, IDLI)),
        ("CART_CHANGED", lambda s, user: add_to_cart(s, user, UPMA, 2)),
        ("CART_CHANGED", lambda s, user: add_to_cart(s, user, UPMA, 0, mode="set")),
        ("CART_CHANGED", lambda s, user: add_to_cart(s, user, UPMA, mode="set", max_total=5000)),
        ("CART_CHANGED", lambda s, user: change(s, Dish, UPMA, price=344)),
        ("CART_CHANGED", lambda s, user: change(s, User, user, address="New address")),
        ("CART_CHANGED", lambda s, user: change(s, User, user, lat=12.95, lng=77.6)),
        ("RESTAURANT_CLOSED", lambda s, user: change(s, Restaurant, "R001", is_open=False)),
        ("POLICY_VIOLATION", lambda s, user: change(s, User, user, allergens=["Tree Nuts"])),
        ("POLICY_VIOLATION", lambda s, user: change(s, Dish, UPMA, veg_type="nonveg")),
    ],
)
def test_change_after_preview_is_refused(session, code, make_change):
    user = new_user(session, diet="veg", address="12 MG Road")
    add_to_cart(session, user, UPMA)
    confirmation_id = preview_order(session, user, now=NOW).confirmation_id
    make_change(session, user)
    refused(code, place_order, session, user, confirmation_id, now=NOW)
    assert order_count(session, user) == 0
    assert session.get_one(Confirmation, confirmation_id).used_at is None


@pytest.mark.parametrize(
    ("quantity", "budget", "reasons"),
    [
        (6, None, ["HIGH_VALUE"]),  # 2058
        (2, 500, ["OVER_BUDGET"]),  # 686
        (6, 500, ["HIGH_VALUE", "OVER_BUDGET"]),
    ],
)
def test_second_confirmation(session, quantity, budget, reasons):
    user = new_user(session, default_budget=budget)
    add_to_cart(session, user, DOSA, quantity)
    first_id = preview_order(session, user, now=NOW).confirmation_id
    first = place_order(session, user, first_id, now=NOW)
    assert first.status == "NEEDS_SECOND_CONFIRMATION" and first.order is None
    assert first.reasons == reasons and first.total == quantity * 343
    assert order_count(session, user) == 0 and view_cart(session, user).items
    refused("CONFIRMATION_USED", place_order, session, user, first_id, now=NOW)
    second = place_order(session, user, first.confirmation_id, now=NOW)
    assert second.status == "PLACED" and order_count(session, user) == 1
    refused("CONFIRMATION_USED", place_order, session, user, first.confirmation_id, now=NOW)


def test_only_the_newest_confirmation_is_valid(session):
    user, other = new_user(session), new_user(session)
    for buyer in (user, other):
        add_to_cart(session, buyer, DOSA)
    others_id = preview_order(session, other, now=NOW).confirmation_id
    old = preview_order(session, user, now=NOW).confirmation_id
    new = preview_order(session, user, now=NOW).confirmation_id
    refused("CONFIRMATION_USED", place_order, session, user, old, now=NOW)
    assert place_order(session, user, new, now=NOW).status == "PLACED"
    add_to_cart(session, user, DOSA)  # the identical cart again must not revive an old id
    for confirmation_id in (old, new):
        refused("CONFIRMATION_USED", place_order, session, user, confirmation_id, now=NOW)
    assert order_count(session, user) == 1
    assert place_order(session, other, others_id, now=NOW).status == "PLACED"


def test_new_preview_replaces_a_second_confirmation(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA, 6)
    first = place_order(session, user, preview_order(session, user, now=NOW).confirmation_id, now=NOW)
    preview_order(session, user, now=NOW)
    refused("CONFIRMATION_USED", place_order, session, user, first.confirmation_id, now=NOW)
    assert order_count(session, user) == 0


def test_refused_preview_keeps_the_current_confirmation(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA)
    confirmation_id = preview_order(session, user, now=NOW).confirmation_id
    refused("POLICY_VIOLATION", preview_order, session, user, max_total=100, now=NOW)
    assert place_order(session, user, confirmation_id, now=NOW).status == "PLACED"


def test_untracked_allergen_warnings_everywhere(session):
    user = new_user(session, allergens=["sesame", "dairy"])
    cart = add_to_cart(session, user, DOSA)
    assert len(cart.allergen_warnings) == 1 and "sesame" in cart.allergen_warnings[0]
    assert search_restaurants(session, user).allergen_warnings == cart.allergen_warnings
    assert get_menu(session, user, "R001").allergen_warnings == cart.allergen_warnings
    assert preview_order(session, user).allergen_warnings == cart.allergen_warnings


def test_second_confirmation_is_rechecked(session):
    user = new_user(session)
    add_to_cart(session, user, DOSA, 6)
    first = place_order(session, user, preview_order(session, user, now=NOW).confirmation_id, now=NOW)
    add_to_cart(session, user, DOSA)
    refused("CART_CHANGED", place_order, session, user, first.confirmation_id, now=NOW)


# Concurrency, with real commits


def run_together(*calls) -> list:
    """Run each call in its own thread and transaction. Returns results or error codes."""
    barrier = Barrier(len(calls))

    def run(call):
        barrier.wait()
        try:
            with transaction() as session:
                return call(session)
        except CommerceError as error:
            return error.code

    with ThreadPoolExecutor(len(calls)) as pool:
        return list(pool.map(run, calls))


@pytest.mark.parametrize("attempt", range(5))
@pytest.mark.parametrize("same_id", [True, False])
def test_concurrent_place_order_gives_one_order(same_id, attempt):
    with transaction() as session:
        user = new_user(session)
        add_to_cart(session, user, DOSA)
        first = preview_order(session, user).confirmation_id
        second = first if same_id else preview_order(session, user).confirmation_id
    results = run_together(
        lambda session: place_order(session, user, first).status,
        lambda session: place_order(session, user, second).status,
    )
    assert sorted(results) == ["CONFIRMATION_USED", "PLACED"]
    assert same_id or results[1] == "PLACED"  # the newest id is the one that works
    with transaction() as session:
        assert order_count(session, user) == 1


@pytest.mark.parametrize("attempt", range(5))
def test_concurrent_previews_leave_one_valid_confirmation(attempt):
    with transaction() as session:
        user = new_user(session)
        add_to_cart(session, user, DOSA)
    ids = run_together(*[lambda session: preview_order(session, user).confirmation_id] * 4)
    with transaction() as session:
        valid = select(Confirmation.id).where(
            Confirmation.user_id == user, Confirmation.used_at.is_(None)
        )
        assert len(session.scalars(valid).all()) == 1
    results = run_together(*[lambda s, id=id: place_order(s, user, id).status for id in ids])
    assert sorted(results) == ["CONFIRMATION_USED"] * 3 + ["PLACED"]


@pytest.mark.parametrize("attempt", range(5))
def test_concurrent_preview_and_place(attempt):
    with transaction() as session:
        user = new_user(session)
        add_to_cart(session, user, DOSA)
        confirmation_id = preview_order(session, user).confirmation_id
    placed, previewed = run_together(
        lambda session: place_order(session, user, confirmation_id).status,
        lambda session: preview_order(session, user).total,
    )
    assert (placed, previewed) in {("PLACED", "CART_EMPTY"), ("CONFIRMATION_USED", 343)}


@pytest.mark.parametrize("attempt", range(5))
def test_concurrent_first_adds_share_one_cart(attempt):
    with transaction() as session:
        user = new_user(session)
    run_together(*[lambda session: add_to_cart(session, user, DOSA)] * 4)
    with transaction() as session:
        assert quantities(view_cart(session, user)) == {DOSA: 4}
        assert session.scalar(select(func.count()).select_from(Cart).where(Cart.user_id == user)) == 1


def test_simulator_skips_locked_orders():
    with transaction() as session:
        user = new_user(session)
        order = buy(session, user)
    due = NOW + timedelta(days=1)
    with transaction() as holder:
        holder.scalar(select(Order).where(Order.id == order.id).with_for_update())
        with transaction() as session:
            advance_due_orders(session, due)
        with transaction() as session:
            assert track_order(session, user, order.id).status == "PLACED"
    with transaction() as session:
        cancel_order(session, user, order.id)


# Tracking, cancelling and the simulator


def test_lifecycle(session):
    user = new_user(session)
    order = buy(session, user)
    step = timedelta(seconds=settings.sim_step_seconds)
    advance_due_orders(session, NOW + step - timedelta(seconds=1))
    assert track_order(session, user).status == "PLACED"
    expected = ["PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED"]
    for number, status in enumerate(expected[1:], start=1):
        advance_due_orders(session, NOW + step * number)
        advance_due_orders(session, NOW + step * number)  # no longer due, so nothing moves
        assert track_order(session, user, order.id).status == status
    advance_due_orders(session, NOW + timedelta(days=1))
    events = track_order(session, user).events
    assert [event.status for event in events] == expected
    assert [event.created_at for event in events] == [NOW + step * n for n in range(5)]
    assert session.get_one(Order, order.id).next_transition_at is None


def test_late_simulator_moves_one_step(session):
    user = new_user(session)
    buy(session, user)
    advance_due_orders(session, NOW + timedelta(days=1))
    assert track_order(session, user).status == "ACCEPTED"


@pytest.mark.parametrize("steps", range(5))
def test_cancel(session, steps):
    user = new_user(session)
    order = buy(session, user)
    step = timedelta(seconds=settings.sim_step_seconds)
    for number in range(1, steps + 1):
        advance_due_orders(session, NOW + step * number)
    if steps > 1:
        refused("CANNOT_CANCEL", cancel_order, session, user, order.id)
        return
    cancelled = cancel_order(session, user, order.id, now=NOW)
    assert cancelled.status == "CANCELLED" and cancelled.events[-1].status == "CANCELLED"
    advance_due_orders(session, NOW + timedelta(days=1))
    assert track_order(session, user, order.id) == cancelled
    refused("CANNOT_CANCEL", cancel_order, session, user, order.id)


def test_track_latest_order(session):
    user = new_user(session)
    refused("ORDER_NOT_FOUND", track_order, session, user)
    old = buy(session, user)
    new = buy(session, user, now=NOW + timedelta(minutes=1))
    assert track_order(session, user).id == new.id
    assert track_order(session, user, old.id).id == old.id


def test_users_cannot_touch_each_other(session):
    alice, bob = new_user(session), new_user(session)
    order = buy(session, bob)
    add_to_cart(session, bob, IDLI)
    assert view_cart(session, alice).items == []
    refused("ORDER_NOT_FOUND", track_order, session, alice)
    refused("ORDER_NOT_FOUND", track_order, session, alice, order.id)
    refused("ORDER_NOT_FOUND", cancel_order, session, alice, order.id)
    add_to_cart(session, alice, DOSA)
    assert quantities(view_cart(session, bob)) == {IDLI: 1}
    assert track_order(session, bob, order.id).status == "PLACED"


def test_unknown_user(session):
    for call in (search_restaurants, view_cart, preview_order):
        refused("USER_NOT_FOUND", call, session, uuid4())
    refused("USER_NOT_FOUND", add_to_cart, session, uuid4(), DOSA)
