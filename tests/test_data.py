from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.db import transaction
from app.models import Cart, CartItem, Confirmation, Dish, Order, Restaurant, User
from app.seed import seed
from conftest import check_test_database

pytestmark = pytest.mark.usefixtures("seeded_db")


def make_user(**changes) -> User:
    user_id = uuid4()
    values = {"id": user_id, "email": f"{user_id}@example.com", "name": "Test", "diet": "veg", "city": "Pune"}
    return User(**values | changes)


def make_confirmation(user: User) -> Confirmation:
    return Confirmation(
        id=str(uuid4()),
        user_id=user.id,
        cart_hash="hash",
        cart_snapshot={"items": []},
        total=343,
        stage=1,
        expires_at=datetime.now(UTC) + timedelta(minutes=5),
    )


def make_order(user: User, confirmation: Confirmation) -> Order:
    return Order(
        id=uuid4(),
        user_id=user.id,
        restaurant_id="R001",
        confirmation_id=confirmation.id,
        total=343,
        status="PLACED",
        delivery_address="1 Test Street",
        eta_minutes=30,
    )


def assert_rejected(constraint: str, *rows) -> None:
    """Saving the rows must fail on exactly this constraint."""
    with pytest.raises(IntegrityError) as error:
        with transaction() as session:
            for row in rows:
                session.add(row)
                session.flush()
    assert error.value.orig.diag.constraint_name == constraint


def test_row_counts():
    with transaction() as session:
        assert session.scalar(select(func.count()).select_from(Restaurant)) == 120
        assert session.scalar(select(func.count()).select_from(Dish)) == 3000
        cities = session.execute(select(Restaurant.city, func.count()).group_by(Restaurant.city)).all()
        menus = session.execute(select(Dish.restaurant_id, func.count()).group_by(Dish.restaurant_id)).all()
    assert len(cities) == 6 and {count for _, count in cities} == {20}
    assert len(menus) == 120 and {count for _, count in menus} == {25}


def test_closed_restaurants():
    with transaction() as session:
        closed = session.scalars(select(Restaurant.id).where(~Restaurant.is_open).order_by(Restaurant.id)).all()
    assert closed == ["R013", "R026", "R039", "R052", "R065", "R078", "R091", "R104", "R117"]


def test_first_dish():
    with transaction() as session:
        dish = session.get_one(Dish, "D0001")
        assert (dish.name, dish.restaurant_id, dish.price, dish.veg_type, dish.allergens) == (
            "Mysore Masala Dosa", "R001", 343, "veg", [],
        )


def test_spice_and_allergen_counts():
    with transaction() as session:
        assert session.scalar(select(func.count()).where(Dish.spice_level == 0)) == 430
        assert session.scalar(select(func.count()).where(func.cardinality(Dish.allergens) == 0)) == 875


def test_seeding_again_restores_dishes_and_keeps_user_data():
    user = make_user(name="Existing")
    cart = Cart(id=uuid4(), user_id=user.id, restaurant_id="R001")
    confirmation = make_confirmation(user)
    order = make_order(user, confirmation)
    user_id, cart_id, order_id = user.id, cart.id, order.id
    with transaction() as session:
        for row in (user, cart, confirmation, order):
            session.add(row)
            session.flush()
        session.add(CartItem(cart_id=cart_id, dish_id="D0001", quantity=2))
        session.get_one(Dish, "D0001").price = 1

    assert seed() == {"restaurants": 120, "dishes": 3000}

    with transaction() as session:
        assert session.get_one(Dish, "D0001").price == 343
        assert session.get_one(User, user_id).name == "Existing"
        assert session.get_one(CartItem, (cart_id, "D0001")).quantity == 2
        saved_order = session.get_one(Order, order_id)
        assert saved_order.status == "PLACED"
        assert saved_order.placed_at.utcoffset() == timedelta(0)


def test_rejects_second_cart_for_same_user():
    user = make_user()
    assert_rejected("carts_user_id_key", user, Cart(user_id=user.id), Cart(user_id=user.id))


def test_rejects_quantity_zero():
    user = make_user()
    cart = Cart(id=uuid4(), user_id=user.id)
    item = CartItem(cart_id=cart.id, dish_id="D0001", quantity=0)
    assert_rejected("cart_items_quantity_positive", user, cart, item)


def test_rejects_invalid_diet():
    assert_rejected("users_diet_valid", make_user(diet="vegan"))


def test_rejects_two_orders_with_same_confirmation():
    user = make_user()
    confirmation = make_confirmation(user)
    orders = make_order(user, confirmation), make_order(user, confirmation)
    assert_rejected("orders_confirmation_id_key", user, confirmation, *orders)


def test_transaction_rolls_back_on_error():
    user = make_user()
    user_id = user.id
    with pytest.raises(RuntimeError):
        with transaction() as session:
            session.add(user)
            session.flush()
            raise RuntimeError("boom")
    with transaction() as session:
        assert session.get(User, user_id) is None


@pytest.mark.parametrize(
    "test_url",
    [
        None,
        "postgresql+psycopg://twiggy:twiggy@127.0.0.1:5432/twiggy",
        "postgresql://other:secret@localhost/twiggy",  # same database, spelled differently
    ],
)
def test_refuses_to_run_against_the_main_database(test_url):
    with pytest.raises(pytest.exit.Exception):
        check_test_database("postgresql+psycopg://twiggy:twiggy@127.0.0.1:5432/twiggy", test_url)
