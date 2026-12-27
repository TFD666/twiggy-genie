"""Creating users and changing their profile."""

from typing import Annotated
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app import geo
from app.auth import hash_password, normalize_email
from app.commerce.search import allergen_warnings, load_user
from app.errors import CommerceError
from app.models import GoogleAccount, User
from app.policy import normalize_allergens, normalize_diet

MAX_KM_FROM_CENTRE = 50
DIETS_BY_STRICTNESS = ("nonveg", "eggetarian", "veg", "jain")

Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=100)]
Address = Annotated[str, StringConstraints(strip_whitespace=True, max_length=300)]
Allergens = Annotated[list[Annotated[str, Field(max_length=100)]], Field(max_length=50)]
Budget = Annotated[int, Field(ge=1)]
Latitude = Annotated[float, Field(ge=-90, le=90, allow_inf_nan=False)]
Longitude = Annotated[float, Field(ge=-180, le=180, allow_inf_nan=False)]


class GoogleSignupRequest(BaseModel):
    """The profile of a new user. The email comes from Google."""

    name: Name
    city: str
    diet: str
    allergens: Allergens
    address: Address | None = None
    lat: Latitude | None = None
    lng: Longitude | None = None
    default_budget: Budget | None = None


class SignupRequest(GoogleSignupRequest):
    email: str
    password: str


class ProfileUpdate(BaseModel):
    """Only the fields that are sent change. The first four cannot be null."""

    name: Name = None
    city: str = None
    diet: str = None
    allergens: Allergens = None
    address: Address | None = None
    lat: Latitude | None = None
    lng: Longitude | None = None
    default_budget: Budget | None = None


class EvalTokenRequest(BaseModel):
    diet: str
    allergens: Allergens | None = None
    city: str
    budget: Budget | None = None


class Profile(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    email: str
    name: str
    city: str
    diet: str
    allergens: list[str]
    address: str | None
    lat: float | None
    lng: float | None
    default_budget: int | None
    allergen_warnings: list[str] = []


def _normalize(values: dict) -> dict:
    """Clean the profile fields that are present."""
    values = dict(values)
    if "city" in values:
        values["city"] = geo.normalize_city(values["city"])
    if "diet" in values:
        try:
            values["diet"] = normalize_diet(values["diet"])
        except ValueError:
            raise CommerceError(
                "INVALID_DIET", "The diet must be veg, eggetarian, nonveg or jain."
            ) from None
    if "allergens" in values:
        values["allergens"] = sorted(normalize_allergens(values["allergens"]))
    if "address" in values:
        values["address"] = values["address"] or None
    return values


def _check_location(city: str, lat: float | None, lng: float | None) -> None:
    if lat is None and lng is None:
        return
    if lat is None or lng is None:
        raise CommerceError("INVALID_LOCATION", "Send lat and lng together.")
    if geo.distance_km(geo.CITY_CENTRES[city], (lat, lng)) > MAX_KM_FROM_CENTRE:
        raise CommerceError(
            "INVALID_LOCATION", f"That location is more than {MAX_KM_FROM_CENTRE} km from {city}."
        )


def _add_user(session: Session, **values) -> User:
    user = User(id=uuid4(), **values)
    try:
        with session.begin_nested():
            session.add(user)
    except IntegrityError:
        raise CommerceError("EMAIL_TAKEN", "An account with that email already exists.") from None
    return user


def sign_up(session: Session, request: SignupRequest) -> User:
    values = _normalize(request.model_dump(exclude={"email", "password"}))
    _check_location(values["city"], values["lat"], values["lng"])
    return _add_user(
        session,
        email=normalize_email(request.email),
        password_hash=hash_password(request.password),
        **values,
    )


def sign_up_with_google(
    session: Session, request: GoogleSignupRequest, google_id: str, email: str
) -> User:
    """An account without a password. An email that already has an account is refused, never linked."""
    values = _normalize(request.model_dump())
    _check_location(values["city"], values["lat"], values["lng"])
    user = _add_user(session, email=email, **values)
    session.add(GoogleAccount(google_id=google_id, user_id=user.id))
    return user


def create_eval_user(
    session: Session, request: EvalTokenRequest, name: str = "Eval user"
) -> User:
    """A throwaway user for automated tests. Without a password it can never log in."""
    values = _normalize(
        {"city": request.city, "diet": request.diet, "allergens": request.allergens or []}
    )
    return _add_user(
        session,
        email=f"eval-{uuid4()}@eval.invalid",
        name=name,
        default_budget=request.budget,
        is_eval=True,
        **values,
    )


def view_profile(session: Session, user_id: UUID) -> Profile:
    user = load_user(session, user_id)
    profile = Profile.model_validate(user)
    profile.allergen_warnings = allergen_warnings(user)
    return profile


def update_profile(session: Session, user_id: UUID, request: ProfileUpdate) -> Profile:
    user = load_user(session, user_id)
    changes = _normalize(request.model_dump(exclude_unset=True))
    city = changes.get("city", user.city)
    if "lat" in changes or "lng" in changes:
        _check_location(city, changes.get("lat"), changes.get("lng"))
        changes = {"lat": None, "lng": None} | changes
    if "address" in changes and changes["address"] != user.address:
        # The old coordinates belong to the old address, so the ETA must not use them.
        changes = {"lat": None, "lng": None} | changes
    if city != user.city:
        # An address or location in the old city would send the order to the wrong place.
        changes = {"address": None, "lat": None, "lng": None} | changes
    for field, value in changes.items():
        setattr(user, field, value)
    session.flush()
    return view_profile(session, user_id)


def add_restriction(
    session: Session, user_id: UUID, allergens: list[str], diet: str | None = None
) -> Profile:
    """Tighten the profile. Allergens are only added, and a looser diet is ignored."""
    # Locked, so two calls at once cannot lose each other's allergens.
    session.execute(select(User.id).where(User.id == user_id).with_for_update())
    current = view_profile(session, user_id)
    changes = {"allergens": [*current.allergens, *allergens]}
    if diet is not None:
        diets = (current.diet, _normalize({"diet": diet})["diet"])
        changes["diet"] = max(diets, key=DIETS_BY_STRICTNESS.index)
    return update_profile(session, user_id, ProfileUpdate(**changes))
