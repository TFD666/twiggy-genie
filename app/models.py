from datetime import datetime
from uuid import UUID, uuid4

from sqlalchemy import (
    ARRAY,
    CheckConstraint,
    DateTime,
    ForeignKey,
    MetaData,
    Text,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

SCHEMA = "twiggy"


class Base(DeclarativeBase):
    metadata = MetaData(schema=SCHEMA)
    type_annotation_map = {
        str: Text,
        datetime: DateTime(timezone=True),
        list[str]: ARRAY(Text),
        dict: JSONB,
    }


class User(Base):
    __tablename__ = "users"
    __table_args__ = (
        CheckConstraint("diet IN ('veg', 'eggetarian', 'nonveg', 'jain')", name="users_diet_valid"),
        CheckConstraint("default_budget > 0", name="users_default_budget_positive"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(unique=True)
    password_hash: Mapped[str | None]
    name: Mapped[str]
    diet: Mapped[str]
    allergens: Mapped[list[str]] = mapped_column(server_default=text("'{}'"))
    city: Mapped[str]
    address: Mapped[str | None]
    lat: Mapped[float | None]
    lng: Mapped[float | None]
    default_budget: Mapped[int | None]
    is_eval: Mapped[bool] = mapped_column(server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class GoogleAccount(Base):
    """The Google account a user signs in with."""

    __tablename__ = "google_accounts"

    google_id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    city: Mapped[str] = mapped_column(index=True)
    cuisine: Mapped[str]
    description: Mapped[str]  # untrusted: never return it from an API, tool or prompt
    lat: Mapped[float]
    lng: Mapped[float]
    rating: Mapped[float]
    open_hours: Mapped[str]
    is_open: Mapped[bool]
    price_band: Mapped[int]


class Dish(Base):
    __tablename__ = "dishes"
    __table_args__ = (
        CheckConstraint("veg_type IN ('veg', 'egg', 'nonveg')", name="dishes_veg_type_valid"),
        # The dataset README says 1 to 5, but 430 dishes have 0.
        CheckConstraint("spice_level BETWEEN 0 AND 5", name="dishes_spice_level_range"),
        CheckConstraint("price > 0", name="dishes_price_positive"),
    )

    id: Mapped[str] = mapped_column(primary_key=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey(Restaurant.id), index=True)
    name: Mapped[str]
    veg_type: Mapped[str]
    jain_friendly: Mapped[bool]
    spice_level: Mapped[int]
    allergens: Mapped[list[str]]
    price: Mapped[int]
    prep_minutes: Mapped[int]
    rating: Mapped[float]


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (CheckConstraint("max_total > 0", name="carts_max_total_positive"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), unique=True)
    restaurant_id: Mapped[str | None] = mapped_column(ForeignKey(Restaurant.id))
    max_total: Mapped[int | None]
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), onupdate=func.now())


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (CheckConstraint("quantity > 0", name="cart_items_quantity_positive"),)

    cart_id: Mapped[UUID] = mapped_column(ForeignKey(Cart.id), primary_key=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey(Dish.id), primary_key=True)
    quantity: Mapped[int]


class Confirmation(Base):
    __tablename__ = "confirmations"
    __table_args__ = (CheckConstraint("stage IN (1, 2)", name="confirmations_stage_valid"),)

    id: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id))
    cart_hash: Mapped[str]
    cart_snapshot: Mapped[dict]
    total: Mapped[int]
    stage: Mapped[int]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    expires_at: Mapped[datetime]
    used_at: Mapped[datetime | None]


class Conversation(Base):
    """A chat in the user's list. What was said is in the checkpoint tables."""

    __tablename__ = "conversations"

    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), primary_key=True)
    id: Mapped[str] = mapped_column(primary_key=True)  # made by the page, so only unique for one user
    title: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


ORDER_STATUS_CHECK = (
    "status IN ('PLACED', 'ACCEPTED', 'PREPARING', 'OUT_FOR_DELIVERY', 'DELIVERED', 'CANCELLED')"
)


class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (CheckConstraint(ORDER_STATUS_CHECK, name="orders_status_valid"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey(User.id), index=True)
    restaurant_id: Mapped[str] = mapped_column(ForeignKey(Restaurant.id))
    # Unique, so one confirmation can never place two orders.
    confirmation_id: Mapped[str] = mapped_column(ForeignKey(Confirmation.id), unique=True)
    total: Mapped[int]
    status: Mapped[str]
    delivery_address: Mapped[str]
    eta_minutes: Mapped[int]
    placed_at: Mapped[datetime] = mapped_column(server_default=func.now())
    next_transition_at: Mapped[datetime | None] = mapped_column(index=True)


class OrderItem(Base):
    __tablename__ = "order_items"
    __table_args__ = (
        CheckConstraint("unit_price > 0", name="order_items_unit_price_positive"),
        CheckConstraint("quantity > 0", name="order_items_quantity_positive"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id), index=True)
    dish_id: Mapped[str] = mapped_column(ForeignKey(Dish.id))
    dish_name: Mapped[str]
    unit_price: Mapped[int]
    quantity: Mapped[int]


class OrderEvent(Base):
    __tablename__ = "order_events"
    __table_args__ = (CheckConstraint(ORDER_STATUS_CHECK, name="order_events_status_valid"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[UUID] = mapped_column(ForeignKey(Order.id), index=True)
    status: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
