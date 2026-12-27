"""Sign in with Google. Google itself is played by a local key and a fake token endpoint."""

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr
from sqlalchemy import func, select

from app import google
from app.db import transaction
from app.models import GoogleAccount, User
from tests.test_api import bearer, client, fresh_limits, signup_body  # noqa: F401

pytestmark = pytest.mark.usefixtures("seeded_db")

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PROFILE = {"name": "Asha", "city": "Pune", "diet": "veg", "allergens": ["peanut"]}


@pytest.fixture
def signed_in(client, monkeypatch):  # noqa: F811
    """Run the flow up to the callback's answer. Changes replace claims, or the key or state."""
    monkeypatch.setattr(google.settings, "app_url", "https://twiggy.test/")
    monkeypatch.setattr(google.settings, "google_client_id", "our-app")
    monkeypatch.setattr(google.settings, "google_client_secret", SecretStr("hush"))
    keys = SimpleNamespace(get_signing_key_from_jwt=lambda _: SimpleNamespace(key=KEY.public_key()))
    monkeypatch.setattr(google, "google_keys", lambda: keys)

    def run(key=KEY, state=None, **changes):
        start = client.get("/api/auth/google/start", follow_redirects=False)
        sent = {name: value[0] for name, value in parse_qs(urlsplit(start.headers["location"]).query).items()}
        assert sent["redirect_uri"] == "https://twiggy.test/api/auth/google/callback"
        assert sent["code_challenge_method"] == "S256" and "hush" not in start.headers["location"]
        now = datetime.now(UTC)
        claims = {
            "iss": "https://accounts.google.com", "aud": "our-app", "sub": "g-1", "iat": now,
            "exp": now + timedelta(hours=1), "nonce": sent["nonce"],
            "email": "new@example.com", "email_verified": True,
        } | changes

        def post(url, data, timeout):
            assert url == google.TOKEN_URL and data["code_verifier"] not in start.headers["location"]
            token = jwt.encode(claims, key, algorithm="RS256")
            return httpx.Response(200, json={"id_token": token}, request=httpx.Request("POST", url))

        monkeypatch.setattr(google.httpx, "post", post)
        query = {"code": "c", "state": state or sent["state"]}
        return client.get("/api/auth/google/callback", params=query, follow_redirects=False)

    return run


def count(model) -> int:
    with transaction() as session:
        return session.scalar(select(func.count()).select_from(model))


def test_new_user_fills_in_the_profile_first_then_logs_in(client, signed_in):  # noqa: F811
    before = count(User)
    ids = {"sub": f"g-{uuid4()}", "email": f"{uuid4()}@Example.com"}
    answer = signed_in(**ids)
    assert answer.headers["location"] == "/#google-signup"
    assert count(User) == before and client.get("/api/me").status_code == 401

    # An email or Google id in the request changes nothing.
    body = PROFILE | {"email": "someone@else.com", "google_id": "g-x"}
    created = client.post("/api/auth/google/signup", json=body)
    assert created.status_code == 204 and not created.content
    me = client.get("/api/me").json()
    assert (me["email"], me["city"], me["diet"]) == (ids["email"].lower(), "Pune", "veg")
    with transaction() as session:
        assert session.get(GoogleAccount, ids["sub"]).user_id == session.scalar(
            select(User.id).where(User.email == ids["email"].lower())
        )

    client.cookies.clear()
    assert signed_in(**ids).headers["location"] == "/app"  # the second time there is no form
    assert client.get("/api/me").json()["email"] == me["email"]


def test_password_account_is_not_linked(client, signed_in):  # noqa: F811
    body = signup_body()
    client.post("/api/auth/signup", json=body)
    client.cookies.clear()
    answer = signed_in(sub=f"g-{uuid4()}", email=body["email"].upper())
    assert answer.headers["location"] == "/#google-email-taken"
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/auth/google/signup", json=PROFILE).status_code == 401


@pytest.mark.parametrize(
    "changes",
    [
        {"email_verified": False}, {"email_verified": "true"}, {"email": None}, {"nonce": "other"},
        {"aud": "another-app"}, {"iss": "https://evil.test"}, {"key": OTHER_KEY}, {"state": "other"},
        {"exp": datetime(2020, 1, 1, tzinfo=UTC)},
    ],
    ids=lambda changes: next(iter(changes)),
)
def test_untrusted_answers_are_refused(client, signed_in, changes):  # noqa: F811
    answer = signed_in(**changes)
    assert answer.headers["location"] == "/#google-failed"
    assert client.post("/api/auth/google/signup", json=PROFILE).status_code == 401
    assert client.get("/api/me").status_code == 401


def test_callback_needs_the_browser_that_started(client, signed_in):  # noqa: F811
    signed_in(email_verified=False)
    client.cookies.clear()
    answer = client.get("/api/auth/google/callback?code=c&state=s", follow_redirects=False)
    assert answer.headers["location"] == "/#google-failed"


def test_signup_cookie_is_not_a_login(client, signed_in):  # noqa: F811
    signed_in(sub=f"g-{uuid4()}", email=f"{uuid4()}@example.com")
    cookie = client.cookies.get(google.SIGNUP_COOKIE)
    assert cookie
    client.cookies.clear()
    assert client.get("/api/me", headers=bearer(cookie)).status_code == 401


def test_hidden_without_the_variables(client, monkeypatch):  # noqa: F811
    monkeypatch.setattr(google.settings, "google_client_id", None)
    assert client.get("/api/auth/google").json() == {"enabled": False}
    assert client.get("/api/auth/google/start", follow_redirects=False).headers["location"] == "/"


def test_own_token_only(client):  # noqa: F811
    token = client.post("/api/auth/signup", json=signup_body()).json()["token"]
    client.cookies.clear()
    answer = client.get("/api/me/token", headers=bearer(token))
    assert answer.text == token and answer.headers["cache-control"] == "no-store"
