import json
import logging
import re
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import jwt
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from sqlalchemy import delete, text
from sqlalchemy.exc import DBAPIError

from app import api, auth, main, pages
from app.config import Settings, settings
from app.db import transaction
from app.errors import CommerceError
from app.models import Restaurant, User
from app.rate_limit import RateLimiter

pytestmark = pytest.mark.usefixtures("seeded_db")

DATA = Path(__file__).parent.parent / "data"
DESCRIPTIONS = {
    row["description"] for row in json.loads((DATA / "restaurants.json").read_text(encoding="utf-8"))
}
DOSA = "D0001"  # R001 in Bengaluru, 343, veg, no allergens
CLOSED_DISH = "D0301"  # R013 in Bengaluru, closed
PASSWORD = "correct horse battery"


class CheckedClient(TestClient):
    """Checks every response for things that must never leave the server."""

    def request(self, *args, **kwargs):
        response = super().request(*args, **kwargs)
        for secret in ("password_hash", "$argon2", "Traceback", "SELECT ", PASSWORD, *DESCRIPTIONS):
            assert secret not in response.text
        if response.status_code >= 400:
            assert set(response.json()) == {"error"}
            assert set(response.json()["error"]) == {"code", "message", "details"}
        return response


@pytest.fixture(autouse=True)
def fresh_limits():
    auth.login_limiter.clear()
    api.eval_limiter.clear()
    api.demo_limiter.clear()
    api.signup_limiter.clear()


@pytest.fixture
def client():
    return CheckedClient(main.app, raise_server_exceptions=False)


def signup_body(**changes) -> dict:
    values = {
        "email": f"{uuid4()}@example.com",
        "password": PASSWORD,
        "name": "Asha",
        "city": "bangalore",
        "diet": "Non-Veg",
        "allergens": ["Peanuts", "sesame"],
    }
    return values | changes


def bearer(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def eval_user(client, **changes) -> dict:
    """Headers for a new user."""
    body = {"diet": "nonveg", "city": "Bengaluru"} | changes
    return bearer(client.post("/api/eval/token", json=body).json()["token"])


def user_id_of(headers: dict) -> UUID:
    return auth.verify_token(headers["Authorization"].removeprefix("Bearer "))


def failed(response, status: int, code: str) -> dict:
    assert (response.status_code, response.json()["error"]["code"]) == (status, code)
    return response.json()["error"]


# Signup, login, logout


def test_signup_and_me(client):
    body = signup_body(email="  Asha.%s@Example.COM " % uuid4().hex)
    response = client.post("/api/auth/signup", json=body)
    assert response.status_code == 200
    assert set(response.json()) == {"token", "profile"}
    profile = response.json()["profile"]
    assert profile["email"] == body["email"].strip().lower()
    assert (profile["city"], profile["diet"]) == ("Bengaluru", "nonveg")
    assert profile["allergens"] == ["peanut", "sesame"]
    assert len(profile["allergen_warnings"]) == 1 and "sesame" in profile["allergen_warnings"][0]
    client.cookies.clear()
    assert client.get("/api/me", headers=bearer(response.json()["token"])).json() == profile


def test_duplicate_email_in_other_casing(client):
    body = signup_body()
    assert client.post("/api/auth/signup", json=body).status_code == 200
    again = client.post("/api/auth/signup", json=body | {"email": body["email"].upper()})
    failed(again, 409, "EMAIL_TAKEN")


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"email": "no-at-sign"}, "INVALID_EMAIL"),
        ({"email": "a@b"}, "INVALID_EMAIL"),
        ({"password": "short12"}, "INVALID_PASSWORD"),
        ({"password": "x" * 129}, "INVALID_PASSWORD"),
        ({"city": "Kolkata"}, "UNKNOWN_CITY"),
        ({"diet": "vegan"}, "INVALID_DIET"),
        ({"lat": 12.97}, "INVALID_LOCATION"),
        ({"lat": 19.07, "lng": 72.87}, "INVALID_LOCATION"),  # Mumbai
        ({"lat": 200, "lng": 72.87}, "INVALID_INPUT"),
        ({"name": "  "}, "INVALID_INPUT"),
        ({"default_budget": 0}, "INVALID_INPUT"),
        ({"default_budget": 10**12}, "INVALID_INPUT"),
        ({"name": "nul\x00"}, "INVALID_INPUT"),
        ({"name": "\ud800"}, "INVALID_INPUT"),
        ({"allergens": "peanut"}, "INVALID_INPUT"),
    ],
)
def test_bad_signup(client, changes, code):
    # json.dumps, because httpx itself refuses to send the lone surrogate.
    body, headers = json.dumps(signup_body(**changes)), {"Content-Type": "application/json"}
    error = failed(client.post("/api/auth/signup", content=body, headers=headers), 422, code)
    if "fields" in error["details"]:
        assert error["details"]["fields"][0]["field"] == f"body.{next(iter(changes))}"


def test_password_length_limits(client):
    for password in ("x" * 8, "x" * 128):
        assert client.post("/api/auth/signup", json=signup_body(password=password)).status_code == 200


def test_validation_error_does_not_echo_input(client):
    response = client.post("/api/auth/login", json={"email": "a@b.co", "password": {"x": "hunter2-secret"}})
    error = failed(response, 422, "INVALID_INPUT")
    assert error["details"]["fields"][0]["field"] == "body.password"
    assert "hunter2" not in response.text
    headers = {"Content-Type": "application/json"}
    broken = client.post("/api/auth/login", content="{not json", headers=headers)
    failed(broken, 422, "INVALID_INPUT")


def test_login_cookie_and_logout(client):
    body = signup_body()
    client.post("/api/auth/signup", json=body)
    client.cookies.clear()
    credentials = {"email": body["email"].upper(), "password": PASSWORD}
    response = client.post("/api/auth/login", json=credentials)
    assert response.status_code == 200 and set(response.json()) == {"token", "profile"}
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie and "Secure" not in cookie
    assert client.get("/api/me").status_code == 200  # the cookie alone is enough
    assert client.post("/api/auth/logout").status_code == 204
    failed(client.get("/api/me"), 401, "NOT_AUTHENTICATED")


def test_secure_cookie(client, monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    assert "Secure" in client.post("/api/auth/signup", json=signup_body()).headers["set-cookie"]


def test_bad_header_never_falls_back_to_cookie(client):
    token = client.post("/api/auth/signup", json=signup_body()).json()["token"]
    assert client.get("/api/me").status_code == 200
    for header in ("Bearer wrong", "Bearer ", "", f"Basic {token}", token):
        failed(client.get("/api/me", headers={"Authorization": header}), 401, "NOT_AUTHENTICATED")


def test_login_error_is_the_same_for_email_and_password(client, monkeypatch):
    body = signup_body()
    client.post("/api/auth/signup", json=body)
    checked = []
    real_verify = auth.PasswordHasher.verify
    monkeypatch.setattr(
        auth.PasswordHasher, "verify", lambda *args: checked.append(1) or real_verify(*args)
    )
    wrong = client.post("/api/auth/login", json={"email": body["email"], "password": "wrong password"})
    unknown = client.post("/api/auth/login", json={"email": "nobody@example.com", "password": PASSWORD})
    failed(wrong, 401, "INVALID_LOGIN")
    assert wrong.json() == unknown.json()
    assert len(checked) == 2  # the unknown email did the same slow hash check


def test_failed_logins_are_limited_per_email(client):
    body = signup_body()
    client.post("/api/auth/signup", json=body)
    right = {"email": body["email"], "password": PASSWORD}
    wrong = {"email": body["email"].upper(), "password": "wrong password"}
    for _ in range(9):
        failed(client.post("/api/auth/login", json=wrong), 401, "INVALID_LOGIN")
    for _ in range(3):  # successes do not count
        assert client.post("/api/auth/login", json=right).status_code == 200
    failed(client.post("/api/auth/login", json=wrong), 401, "INVALID_LOGIN")
    response = client.post("/api/auth/login", json=wrong)
    failed(response, 429, "RATE_LIMITED")
    assert 1 <= int(response.headers["retry-after"]) <= 60
    other = {"email": "other@example.com", "password": "wrong password"}
    failed(client.post("/api/auth/login", json=other), 401, "INVALID_LOGIN")


def test_signup_limit(client, monkeypatch):
    assert api.signup_limiter.limit == 20
    monkeypatch.setattr(api.signup_limiter, "limit", 2)
    for _ in range(2):
        assert client.post("/api/auth/signup", json=signup_body()).status_code == 200
    response = client.post("/api/auth/signup", json=signup_body())
    failed(response, 429, "RATE_LIMITED")
    assert int(response.headers["retry-after"]) > 0


def test_rate_limiter_window():
    limiter = RateLimiter(limit=2)
    limiter.hit("a", now=100)
    limiter.hit("a", now=130)
    with pytest.raises(CommerceError) as error:
        limiter.hit("a", now=140.5)
    assert error.value.details == {"retry_after": 20}
    limiter.hit("b", now=140.5)
    limiter.hit("a", now=160)  # the first hit is now 60 seconds old
    limiter.hit("c", now=300)
    assert set(limiter._hits) == {"c"}  # idle keys are forgotten


# Profile


def test_profile_update(client):
    location = {"address": "12 MG Road", "lat": 12.95, "lng": 77.6}
    client.post("/api/auth/signup", json=signup_body(default_budget=500, **location))
    before = client.get("/api/me").json()
    changes = {"name": "Asha R", "diet": "vegetarian", "allergens": ["Cashew nuts"], "default_budget": None}
    after = client.patch("/api/me", json=changes).json()
    assert after == before | changes | {
        "diet": "veg", "allergens": ["tree_nut"], "allergen_warnings": []
    }
    assert client.patch("/api/me", json={}).json() == after
    assert client.patch("/api/me", json={"city": "BANGALORE"}).json() == after  # same city


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, (None, None, None)),
        ({"address": "1 FC Road"}, ("1 FC Road", None, None)),
        ({"lat": 18.52, "lng": 73.85}, (None, 18.52, 73.85)),
    ],
)
def test_moving_city_clears_the_old_place(client, changes, expected):
    client.post("/api/auth/signup", json=signup_body(address="12 MG Road", lat=12.95, lng=77.6))
    profile = client.patch("/api/me", json={"city": "Pune"} | changes).json()
    assert profile["city"] == "Pune"
    assert (profile["address"], profile["lat"], profile["lng"]) == expected


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"address": "9 Church Street"}, ("9 Church Street", None, None)),
        ({"address": None}, (None, None, None)),
        ({"address": " 12 MG Road "}, ("12 MG Road", 12.95, 77.6)),  # the same address
        ({"lat": 12.99, "lng": 77.7}, ("12 MG Road", 12.99, 77.7)),
        ({"address": "9 Church Street", "lat": 12.99, "lng": 77.7}, ("9 Church Street", 12.99, 77.7)),
        ({"name": "New"}, ("12 MG Road", 12.95, 77.6)),
    ],
)
def test_new_address_clears_the_old_coordinates(client, changes, expected):
    client.post("/api/auth/signup", json=signup_body(address="12 MG Road", lat=12.95, lng=77.6))
    profile = client.patch("/api/me", json=changes).json()
    assert (profile["address"], profile["lat"], profile["lng"]) == expected
    assert client.get("/api/me").json() == profile


@pytest.mark.parametrize(
    ("changes", "code"),
    [
        ({"lat": 12.95}, "INVALID_LOCATION"),
        ({"lat": 12.95, "lng": None}, "INVALID_LOCATION"),
        ({"lat": 18.52, "lng": 73.85}, "INVALID_LOCATION"),  # Pune
        ({"city": "Pune", "lat": 12.95, "lng": 77.6}, "INVALID_LOCATION"),
        ({"city": "Atlantis"}, "UNKNOWN_CITY"),
        ({"diet": "keto"}, "INVALID_DIET"),
        ({"diet": None}, "INVALID_INPUT"),
        ({"allergens": None}, "INVALID_INPUT"),
    ],
)
def test_bad_profile_update_changes_nothing(client, changes, code):
    client.post("/api/auth/signup", json=signup_body(lat=12.95, lng=77.6))
    before = client.get("/api/me").json()
    failed(client.patch("/api/me", json={"name": "New"} | changes), 422, code)
    assert client.get("/api/me").json() == before


# Tokens


def claims(**changes) -> dict:
    now = datetime.now(UTC)
    values = {"sub": str(uuid4()), "iat": now, "exp": now + timedelta(hours=1), "iss": "twiggy", "aud": "twiggy"}
    return {key: value for key, value in (values | changes).items() if value is not None}


def test_rejected_tokens(client):
    headers = eval_user(client)
    user = str(user_id_of(headers))
    good = headers["Authorization"].removeprefix("Bearer ")
    secret = settings.jwt_secret
    head, payload, signature = good.split(".")
    other_payload = jwt.encode(claims(), secret).split(".")[1]
    past = datetime.now(UTC) - timedelta(hours=1)
    bad = {
        "tampered": f"{head}.{other_payload}.{signature}",
        "expired": jwt.encode(claims(sub=user, exp=past), secret),
        "wrong secret": jwt.encode(claims(sub=user), "y" * 40),
        "wrong audience": jwt.encode(claims(sub=user, aud="other"), secret),
        "wrong issuer": jwt.encode(claims(sub=user, iss="other"), secret),
        "alg none": jwt.encode(claims(sub=user), None, algorithm="none"),
        "HS512": jwt.encode(claims(sub=user), secret, algorithm="HS512"),
        "sub not a uuid": jwt.encode(claims(sub="admin"), secret),
        "unknown user": jwt.encode(claims(), secret),
        "garbage": "a.b.c",
    } | {f"no {name}": jwt.encode(claims(**{"sub": user, name: None}), secret) for name in claims()}
    assert client.get("/api/me", headers=bearer(jwt.encode(claims(sub=user), secret))).status_code == 200
    for name, token in bad.items():
        response = client.get("/api/me", headers=bearer(token))
        assert response.status_code == 401, name
        assert response.headers["www-authenticate"] == "Bearer"
    failed(client.get("/api/me"), 401, "NOT_AUTHENTICATED")


def test_deleted_user(client):
    headers = eval_user(client)
    with transaction() as session:
        session.execute(delete(User).where(User.id == user_id_of(headers)))
    failed(client.get("/api/me", headers=headers), 401, "NOT_AUTHENTICATED")


def test_token_lifetimes(client):
    def lifetime(token):
        found = jwt.decode(token, settings.jwt_secret, algorithms=["HS256"], audience="twiggy")
        return timedelta(seconds=found["exp"] - found["iat"])

    signup = client.post("/api/auth/signup", json=signup_body()).json()["token"]
    evaluation = client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"}).json()["token"]
    assert lifetime(signup) == timedelta(days=7)
    assert lifetime(evaluation) == timedelta(hours=24)


def test_every_api_route_needs_a_token(client):
    public = {
        "/api/auth/signup", "/api/auth/login", "/api/auth/logout", "/api/eval/token", "/api/demo",
        "/api/auth/google", "/api/auth/google/signup",
    }
    checked = 0
    for path, methods in client.get("/openapi.json").json()["paths"].items():
        if path.startswith("/api/") and path not in public:
            for method in methods:
                response = client.request(method, path.replace("{order_id}", str(uuid4())))
                failed(response, 401, "NOT_AUTHENTICATED")
                checked += 1
    assert checked == 16


@pytest.mark.parametrize("secret", [None, "too-short"])
def test_app_refuses_to_start_without_a_secret(monkeypatch, secret):
    monkeypatch.delenv("JWT_SECRET")
    if secret:
        monkeypatch.setenv("JWT_SECRET", secret)
    with pytest.raises(ValidationError) as error:
        Settings(_env_file=None, database_url="postgresql://x")
    assert "jwt_secret" in str(error.value) and "too-short" not in str(error.value)


@pytest.mark.parametrize("scheme", ["postgres", "postgresql", "postgresql+psycopg"])
def test_database_urls_use_psycopg(scheme):
    found = Settings(_env_file=None, database_url=f"{scheme}://u:p@host:5432/postgres")
    assert found.database_url == "postgresql+psycopg://u:p@host:5432/postgres"
    assert found.test_database_url is None or "+psycopg://" in found.test_database_url


# Eval tokens


@pytest.mark.parametrize("diet", ["veg", "eggetarian", "nonveg", "jain"])
def test_eval_token(client, diet):
    body = {"diet": diet, "allergens": ["peanuts"], "city": "Bengaluru", "budget": 500}
    first, second = (client.post("/api/eval/token", json=body) for _ in range(2))
    assert first.status_code == 200
    assert set(first.json()) == {"token"} and isinstance(first.json()["token"], str)
    assert "set-cookie" not in first.headers
    profiles = [client.get("/api/me", headers=bearer(r.json()["token"])).json() for r in (first, second)]
    assert profiles[0]["id"] != profiles[1]["id"]
    assert profiles[0]["diet"] == diet and profiles[0]["allergens"] == ["peanut"]
    assert profiles[0]["default_budget"] == 500
    with transaction() as session:
        user = session.get_one(User, UUID(profiles[0]["id"]))
        assert user.is_eval and user.password_hash is None


def test_eval_token_optional_and_bad_fields(client):
    post = lambda **body: client.post("/api/eval/token", json=body)
    assert post(diet="veg", city="Pune").status_code == 200
    assert post(diet="veg", city="Pune", allergens=None, budget=None).status_code == 200
    failed(post(diet="vegan", city="Pune"), 422, "INVALID_DIET")
    failed(post(diet="veg", city="Paris"), 422, "UNKNOWN_CITY")
    failed(post(diet="veg"), 422, "INVALID_INPUT")
    failed(post(diet="veg", city="Pune", budget=0), 422, "INVALID_INPUT")


def test_eval_user_cannot_log_in(client):
    email = client.get("/api/me", headers=eval_user(client)).json()["email"]
    for password in ("", "None", PASSWORD):
        response = client.post("/api/auth/login", json={"email": email, "password": password})
        failed(response, 401, "INVALID_LOGIN")


def test_eval_tokens_can_be_disabled(client, monkeypatch):
    monkeypatch.setattr(settings, "eval_tokens_enabled", False)
    response = client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"})
    failed(response, 404, "EVAL_TOKENS_DISABLED")


def test_eval_token_limit(client, monkeypatch):
    assert api.eval_limiter.limit == 120
    monkeypatch.setattr(api.eval_limiter, "limit", 2)
    for _ in range(2):
        eval_user(client)
    response = client.post("/api/eval/token", json={"diet": "veg", "city": "Pune"})
    failed(response, 429, "RATE_LIMITED")
    assert int(response.headers["retry-after"]) > 0


# Commerce over HTTP


def test_search_and_menu(client):
    headers = eval_user(client, city="Chennai", allergens=["shellfish", "sesame"])
    result = client.get("/api/restaurants", params={"query": "prawn curry"}, headers=headers).json()
    assert result["restaurants"] == [] and result["removed"]["allergen"] == 23
    assert "sesame" in result["allergen_warnings"][0]
    params = {"veg_only": True, "max_price": 300, "min_rating": 3.5, "max_eta_minutes": 90,
              "min_spice": 1, "max_spice": 3, "limit": 2, "cuisine": "biryani"}
    result = client.get("/api/restaurants", params=params, headers=headers).json()
    assert 1 <= len(result["restaurants"]) <= 2
    for found in result["restaurants"]:
        assert found["cuisine"] == "Biryani" and found["rating"] >= 3.5
        for dish in found["dishes"]:
            assert dish["veg_type"] == "veg" and dish["price"] <= 300 and 1 <= dish["spice_level"] <= 3
    everything = client.get("/api/restaurants", params={"limit": 20}, headers=headers).json()
    assert len(everything["restaurants"]) > 10
    for found in everything["restaurants"]:
        assert client.get(f"/api/restaurants/{found['id']}/menu", headers=headers).status_code == 200
    failed(client.get("/api/restaurants/R999/menu", headers=headers), 404, "RESTAURANT_NOT_FOUND")
    failed(client.get("/api/restaurants?limit=0", headers=headers), 422, "INVALID_LIMIT")
    failed(client.get("/api/restaurants?max_price=cheap", headers=headers), 422, "INVALID_INPUT")


def test_full_order(client):
    headers = eval_user(client)
    failed(client.post("/api/orders/preview", headers=headers), 409, "CART_EMPTY")
    failed(client.get("/api/orders/latest", headers=headers), 404, "ORDER_NOT_FOUND")
    cart = client.post("/api/cart/items", json={"dish_id": DOSA, "quantity": 2}, headers=headers).json()
    assert cart["total"] == 686 and client.get("/api/cart", headers=headers).json() == cart
    failed(client.post("/api/orders/preview", json={"max_total": 500}, headers=headers), 422, "POLICY_VIOLATION")
    preview = client.post("/api/orders/preview", headers=headers).json()
    confirmation = {"confirmation_id": preview["confirmation_id"]}
    placed = client.post("/api/orders", json=confirmation, headers=headers)
    assert placed.status_code == 200 and placed.json()["status"] == "PLACED"
    order = placed.json()["order"]
    assert client.get("/api/orders/latest", headers=headers).json() == order
    assert client.get(f"/api/orders/{order['id']}", headers=headers).json() == order
    assert client.get("/api/cart", headers=headers).json()["items"] == []
    failed(client.post("/api/orders", json=confirmation, headers=headers), 409, "CONFIRMATION_USED")
    cancelled = client.post(f"/api/orders/{order['id']}/cancel", headers=headers).json()
    assert cancelled["status"] == "CANCELLED"
    failed(client.post(f"/api/orders/{order['id']}/cancel", headers=headers), 409, "CANNOT_CANCEL")


def test_two_step_order(client):
    headers = eval_user(client)
    client.post("/api/cart/items", json={"dish_id": DOSA, "quantity": 6}, headers=headers)
    first_id = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
    first = client.post("/api/orders", json={"confirmation_id": first_id}, headers=headers)
    assert first.status_code == 200
    assert first.json()["status"] == "NEEDS_SECOND_CONFIRMATION"
    assert first.json()["reasons"] == ["HIGH_VALUE"] and first.json()["order"] is None
    failed(client.get("/api/orders/latest", headers=headers), 404, "ORDER_NOT_FOUND")
    second_id = first.json()["confirmation_id"]
    second = client.post("/api/orders", json={"confirmation_id": second_id}, headers=headers)
    assert second.json()["status"] == "PLACED" and second.json()["total"] == 2058


def test_refusals_over_http(client):
    headers = eval_user(client, diet="jain")
    add = lambda **body: client.post("/api/cart/items", json=body, headers=headers)
    error = failed(add(dish_id=DOSA), 422, "POLICY_VIOLATION")
    assert [violation["code"] for violation in error["details"]["violations"]] == ["DIET"]
    failed(add(dish_id=CLOSED_DISH), 409, "RESTAURANT_CLOSED")
    failed(add(dish_id="D9999"), 404, "DISH_NOT_FOUND")
    failed(add(dish_id="D\x00"), 422, "INVALID_INPUT")
    failed(add(dish_id=DOSA, mode="remove"), 422, "INVALID_INPUT")
    failed(add(dish_id=DOSA, quantity=51), 422, "QUANTITY_LIMIT")
    made_up = client.post("/api/orders", json={"confirmation_id": "made-up"}, headers=headers)
    failed(made_up, 404, "CONFIRMATION_NOT_FOUND")
    failed(client.get("/api/orders/not-a-uuid", headers=headers), 422, "INVALID_INPUT")


def test_restaurant_closed_after_preview(client):
    headers = eval_user(client)
    client.post("/api/cart/items", json={"dish_id": DOSA}, headers=headers)
    confirmation_id = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]

    def set_open(is_open):
        with transaction() as session:
            session.get_one(Restaurant, "R001").is_open = is_open

    set_open(False)
    try:
        response = client.post("/api/orders", json={"confirmation_id": confirmation_id}, headers=headers)
    finally:
        set_open(True)
    failed(response, 409, "RESTAURANT_CLOSED")


def test_users_are_separate(client):
    alice, bob = eval_user(client), eval_user(client)
    bob_id = str(user_id_of(bob))
    client.post("/api/cart/items", json={"dish_id": DOSA}, headers=bob)
    preview = client.post("/api/orders/preview", headers=bob).json()
    stolen = {"confirmation_id": preview["confirmation_id"], "user_id": bob_id}
    failed(client.post("/api/orders", json=stolen, headers=alice), 404, "CONFIRMATION_NOT_FOUND")
    order = client.post("/api/orders", json={"confirmation_id": preview["confirmation_id"]}, headers=bob).json()["order"]
    query = {"user_id": bob_id}
    failed(client.get(f"/api/orders/{order['id']}", params=query, headers=alice), 404, "ORDER_NOT_FOUND")
    failed(client.get("/api/orders/latest", params=query, headers=alice), 404, "ORDER_NOT_FOUND")
    failed(client.post(f"/api/orders/{order['id']}/cancel", params=query, json=query, headers=alice), 404, "ORDER_NOT_FOUND")
    client.post("/api/cart/items", params=query, json={"dish_id": DOSA, "user_id": bob_id}, headers=alice)
    assert client.get("/api/cart", headers=bob).json()["items"] == []
    assert len(client.get("/api/cart", params={"user_id": bob_id}, headers=alice).json()["items"]) == 1
    client.patch("/api/me", json={"name": "Mallory", "id": bob_id, "user_id": bob_id}, headers=alice)
    assert client.get("/api/me", headers=bob).json()["name"] == "Eval user"


# Demo


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("bengaluru", ("Bengaluru", "veg", ["peanut"])),
        ("mumbai", ("Mumbai", "jain", [])),
        ("chennai", ("Chennai", "nonveg", ["shellfish"])),
    ],
)
def test_demo_login(client, name, expected):
    response = client.post("/api/demo", json={"profile": name})
    assert response.status_code == 200
    profile = response.json()
    assert (profile["city"], profile["diet"], profile["allergens"]) == expected
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    assert response.cookies[api.COOKIE_NAME] not in response.text  # only the cookie has the token
    assert client.get("/api/me").json() == profile
    with transaction() as session:
        assert session.get_one(User, UUID(profile["id"])).is_eval


def test_every_demo_is_a_new_user(client):
    first, second = (client.post("/api/demo", json={"profile": "mumbai"}).json() for _ in range(2))
    assert first["id"] != second["id"]


def test_demo_refusals(client, monkeypatch):
    for body in ({}, {"profile": "delhi"}, {"city": "Pune", "diet": "veg"}):
        failed(client.post("/api/demo", json=body), 422, "INVALID_INPUT")

    assert api.demo_limiter.limit == 20
    monkeypatch.setattr(api.demo_limiter, "limit", 1)
    assert client.post("/api/demo", json={"profile": "mumbai"}).status_code == 200
    failed(client.post("/api/demo", json={"profile": "mumbai"}), 429, "RATE_LIMITED")
    eval_user(client)  # the demo's limit never blocks an eval token

    monkeypatch.setattr(settings, "eval_tokens_enabled", False)
    response = client.post("/api/demo", json={"profile": "mumbai"})
    failed(response, 404, "EVAL_TOKENS_DISABLED")
    assert "set-cookie" not in response.headers


# Pages


def test_pages_and_their_files(client):
    for page in ("/", "/app"):
        response = client.get(page)
        assert response.status_code == 200 and response.headers["content-type"].startswith("text/html")
        files = re.findall(r'(?:src|href)="(/static/[^"]+)"', response.text)
        assert len(files) >= 5
        for file in files:
            assert client.get(file).status_code == 200, file
        # The policy would block these, so the page would look broken instead of failing here.
        assert not re.search(r"<script(?![^>]*\bsrc=)|<style|\sstyle=|\son\w+=|https?://", response.text)
    failed(client.get("/static/nope.js"), 404, "NOT_FOUND")
    failed(client.get("/static/%2e%2e/config.py"), 404, "NOT_FOUND")


def test_scripts_never_write_html_or_keep_the_token():
    scripts = [path.read_text(encoding="utf-8") for path in (pages.STATIC / "js").glob("*.js")]
    assert len(scripts) >= 10
    for script in scripts:
        assert not re.search(r"innerHTML|outerHTML|insertAdjacentHTML|document\.write|eval\(", script)
        assert not re.search(r"\.token\b|document\.cookie|https?://", script)


def test_security_headers(client, monkeypatch):
    def crash(*args):
        raise RuntimeError

    monkeypatch.setattr(api, "view_cart", crash)
    responses = {
        path: client.get(path, headers=eval_user(client))
        for path in ("/", "/app", "/static/js/app.js", "/api/me", "/nope", "/api/cart", "/docs")
    }
    assert responses["/api/cart"].status_code == 500  # sent from outside the middleware
    for path, response in responses.items():
        headers = response.headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert headers["referrer-policy"] == "same-origin"
        assert "microphone=(self)" in headers["permissions-policy"]
        if path == "/docs":  # FastAPI's page needs its CDN
            assert "content-security-policy" not in headers
            continue
        policy = dict(rule.split(" ", 1) for rule in headers["content-security-policy"].split("; "))
        assert policy["default-src"] == "'none'" and policy["script-src"] == "'self'"
        assert policy["style-src"] == "'self'" and policy["frame-ancestors"] == "'none'"
        assert "unsafe" not in headers["content-security-policy"]


# App


def test_health_docs_and_unknown_paths(client):
    assert client.get("/health").json() == {"status": "ok"}
    assert "swagger" in client.get("/docs").text.lower()
    assert client.get("/openapi.json").json()["info"]["title"] == "Twiggy Genie"
    failed(client.get("/nope"), 404, "NOT_FOUND")
    failed(client.delete("/health"), 405, "METHOD_NOT_ALLOWED")


def test_unexpected_error_is_generic_and_logged(client, monkeypatch, caplog):
    def crash(*args):
        raise RuntimeError("SELECT secret FROM users")

    monkeypatch.setattr(api, "view_cart", crash)
    headers = eval_user(client)
    error = failed(client.get("/api/cart", headers=headers), 500, "INTERNAL_ERROR")
    assert error["details"] == {} and "secret" not in error["message"]
    assert "RuntimeError" in caplog.text
    assert headers["Authorization"].removeprefix("Bearer ") not in caplog.text


def test_database_errors_do_not_reveal_values():
    with pytest.raises(DBAPIError) as error:
        with transaction() as session:
            session.execute(text("SELECT 1 / 0 WHERE :value = 'hash-to-hide'"), {"value": "hash-to-hide-2"})
            session.execute(text("SELECT nope WHERE :value = ''"), {"value": "hash-to-hide-2"})
    assert "hash-to-hide-2" not in str(error.value)


def test_simulator_loop_survives_a_failure_and_stops(monkeypatch, caplog):
    monkeypatch.setattr(settings, "simulator_enabled", True)
    monkeypatch.setattr(settings, "sim_step_seconds", 0)
    monkeypatch.setattr(main, "SIMULATOR_TICK_SECONDS", 0.02)
    ticks = []
    real_advance = main.advance_due_orders

    def advance(*args):
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("one bad tick")
        return real_advance(*args)

    monkeypatch.setattr(main, "advance_due_orders", advance)
    with CheckedClient(main.app) as client:
        headers = eval_user(client)
        client.post("/api/cart/items", json={"dish_id": DOSA}, headers=headers)
        confirmation_id = client.post("/api/orders/preview", headers=headers).json()["confirmation_id"]
        client.post("/api/orders", json={"confirmation_id": confirmation_id}, headers=headers)
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            order = client.get("/api/orders/latest", headers=headers).json()
            if order["status"] == "DELIVERED":
                break
            time.sleep(0.02)
    assert [event["status"] for event in order["events"]] == [
        "PLACED", "ACCEPTED", "PREPARING", "OUT_FOR_DELIVERY", "DELIVERED",
    ]
    assert "Simulator tick failed" in caplog.text and "one bad tick" in caplog.text
    stopped_at = len(ticks)
    time.sleep(0.2)
    assert len(ticks) == stopped_at


def test_simulator_can_be_turned_off(monkeypatch):
    ticks = []
    monkeypatch.setattr(main, "simulator_tick", lambda: ticks.append(1))
    with CheckedClient(main.app) as client:
        assert client.get("/health").status_code == 200
    assert ticks == []
