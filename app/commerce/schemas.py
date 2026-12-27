"""What commerce returns. No model may have a restaurant description field."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

MatchedOn = Literal["FOOD", "RESTAURANT_NAME"]


class RestaurantSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    city: str
    cuisine: str
    rating: float
    open_hours: str
    is_open: bool
    price_band: int


class DishSummary(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    veg_type: str
    jain_friendly: bool
    spice_level: int
    allergens: list[str]
    price: int
    prep_minutes: int
    rating: float


class HiddenCounts(BaseModel):
    """Dishes left out, by reason. A dish with two reasons is counted under both."""

    closed: int = 0
    diet: int = 0
    allergen: int = 0


class FoundDish(DishSummary):
    eta_minutes: int
    matched_on: MatchedOn | None  # null when there was no query


class FoundRestaurant(RestaurantSummary):
    eta_minutes: int  # of the fastest dish listed here
    dishes: list[FoundDish]


class SearchResult(BaseModel):
    city: str
    restaurants: list[FoundRestaurant]
    matching_dishes: int  # safe matches in open restaurants, before the display limits
    removed: HiddenCounts
    allergen_warnings: list[str]
    hint: str | None = None  # what to try next, when the query matched nothing at all
    available_cuisines: list[str] | None = None  # only when no restaurant was found


class Menu(BaseModel):
    restaurant: RestaurantSummary
    dishes: list[DishSummary]
    hidden: HiddenCounts
    allergen_warnings: list[str]


class Line(BaseModel):
    dish_id: str
    name: str
    veg_type: str
    unit_price: int
    quantity: int
    line_total: int
    problem: str | None = None  # in a cart: why this dish no longer suits the user


class CartView(BaseModel):
    restaurant_id: str | None = None
    restaurant_name: str | None = None
    is_open: bool | None = None  # null when the cart is empty
    items: list[Line] = []
    total: int = 0
    eta_minutes: int | None = None
    max_total: int | None = None
    allergen_warnings: list[str]


class OrderPreview(BaseModel):
    restaurant_id: str
    restaurant_name: str
    items: list[Line]
    total: int
    eta_minutes: int
    delivery_address: str
    max_total: int | None
    confirmation_id: str
    expires_at: datetime
    second_confirmation_reasons: list[str]
    allergen_warnings: list[str]


class OrderEventView(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    status: str
    created_at: datetime


class OrderView(BaseModel):
    id: UUID
    restaurant_id: str
    restaurant_name: str
    status: str
    items: list[Line]
    total: int
    delivery_address: str
    eta_minutes: int
    placed_at: datetime
    events: list[OrderEventView]


class PlaceOrderResult(BaseModel):
    status: Literal["PLACED", "NEEDS_SECOND_CONFIRMATION"]
    total: int
    order: OrderView | None = None
    # Set only when a second confirmation is needed.
    confirmation_id: str | None = None
    expires_at: datetime | None = None
    reasons: list[str] = []
