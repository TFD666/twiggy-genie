"""Sign in with Google: the OpenID Connect code flow on the server, with state, nonce and PKCE."""

import hashlib
import logging
import secrets
from base64 import urlsafe_b64encode
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from urllib.parse import urlencode

import httpx
import jwt
from fastapi import APIRouter, Request, Response
from fastapi.responses import RedirectResponse
from sqlalchemy import select

from app.api import set_token_cookie, signup_limiter
from app.auth import create_token, normalize_email
from app.config import settings
from app.db import transaction
from app.errors import CommerceError
from app.models import GoogleAccount, User
from app.profile import GoogleSignupRequest, sign_up_with_google

AUTHORIZE_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
KEYS_URL = "https://www.googleapis.com/oauth2/v3/certs"
ISSUERS = ["https://accounts.google.com", "accounts.google.com"]

FLOW_COOKIE, SIGNUP_COOKIE = "twiggy_google_flow", "twiggy_google_signup"
COOKIE_PATH = "/api/auth/google"
LIFETIME = timedelta(minutes=15)

logger = logging.getLogger(__name__)
router = APIRouter(prefix=COOKIE_PATH)


class SignInFailed(Exception):
    """The answer from Google cannot be trusted. Never shown or logged with its values."""


def is_enabled() -> bool:
    secret = settings.google_client_secret
    return bool(settings.app_url and settings.google_client_id and secret and secret.get_secret_value())


def callback_url() -> str:
    return f"{settings.app_url.rstrip('/')}{COOKIE_PATH}/callback"


@lru_cache
def google_keys() -> jwt.PyJWKClient:
    return jwt.PyJWKClient(KEYS_URL, timeout=10)


def seal(response: Response, cookie: str, **values: str) -> None:
    """Keep values in a signed cookie. Its audience is its name, so it can never pass as a login."""
    claims = values | {"aud": cookie, "exp": datetime.now(UTC) + LIFETIME}
    response.set_cookie(
        cookie, jwt.encode(claims, settings.jwt_secret, algorithm="HS256"),
        max_age=int(LIFETIME.total_seconds()), path=COOKIE_PATH,
        httponly=True, samesite="lax", secure=settings.cookie_secure,
    )


def unseal(request: Request, cookie: str) -> dict:
    try:
        options = {"require": ["exp", "aud"]}
        return jwt.decode(
            request.cookies.get(cookie, ""), settings.jwt_secret, algorithms=["HS256"], audience=cookie, options=options
        )
    except jwt.PyJWTError:
        raise SignInFailed from None


def google_user(code: str, flow: dict) -> dict:
    """Exchange the code, and return the checked claims of Google's ID token."""
    form = {
        "client_id": settings.google_client_id,
        "client_secret": settings.google_client_secret.get_secret_value(),
        "code": code,
        "code_verifier": flow["verifier"],
        "grant_type": "authorization_code",
        "redirect_uri": callback_url(),
    }
    try:
        token = httpx.post(TOKEN_URL, data=form, timeout=10).raise_for_status().json()["id_token"]
        claims = jwt.decode(
            token, google_keys().get_signing_key_from_jwt(token).key, algorithms=["RS256"],
            audience=settings.google_client_id, issuer=ISSUERS,
            options={"require": ["sub", "exp", "iat", "aud", "iss"]},
        )
    except (httpx.HTTPError, jwt.PyJWTError, KeyError, ValueError):
        raise SignInFailed from None
    if not secrets.compare_digest(str(claims.get("nonce", "")), flow["nonce"]):
        raise SignInFailed
    if claims.get("email_verified") is not True or not claims.get("email"):
        raise SignInFailed
    return claims


@router.get("")
def get_google() -> dict[str, bool]:
    """Whether the page should show the button."""
    return {"enabled": is_enabled()}


@router.get("/start", include_in_schema=False)
def start() -> RedirectResponse:
    if not is_enabled():
        return RedirectResponse("/", 303)
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    query = {
        "client_id": settings.google_client_id, "redirect_uri": callback_url(), "response_type": "code",
        "scope": "openid email", "state": state, "nonce": nonce,
        "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account",
    }
    response = RedirectResponse(f"{AUTHORIZE_URL}?{urlencode(query)}", 303)
    seal(response, FLOW_COOKIE, state=state, nonce=nonce, verifier=verifier)
    return response


@router.get("/callback", include_in_schema=False)
def callback(request: Request, code: str = "", state: str = "") -> RedirectResponse:
    try:
        if not is_enabled() or not code:
            raise SignInFailed
        flow = unseal(request, FLOW_COOKIE)
        if not secrets.compare_digest(state.encode(), flow["state"].encode()):
            raise SignInFailed
        claims = google_user(code, flow)
        email = normalize_email(claims["email"])
    except (SignInFailed, CommerceError):
        logger.warning("A Google sign-in was refused")
        response = RedirectResponse("/#google-failed", 303)
    else:
        with transaction() as session:
            known = select(User).join(GoogleAccount).where(GoogleAccount.google_id == claims["sub"])
            if user := session.scalar(known):
                response = RedirectResponse("/app", 303)
                set_token_cookie(response, create_token(user))
            elif session.scalar(select(User.id).where(User.email == email)):
                response = RedirectResponse("/#google-email-taken", 303)
            else:  # the profile comes first, because Genie needs the city, diet and allergens
                response = RedirectResponse("/#google-signup", 303)
                seal(response, SIGNUP_COOKIE, google_id=claims["sub"], email=email)
    response.delete_cookie(FLOW_COOKIE, path=COOKIE_PATH)
    return response


@router.post("/signup", status_code=204)
def post_google_signup(body: GoogleSignupRequest, request: Request, response: Response) -> None:
    """Create the account after the user filled in the profile. Who they are comes only from the cookie."""
    signup_limiter.hit("everyone")
    try:
        person = unseal(request, SIGNUP_COOKIE)
    except SignInFailed:
        raise CommerceError("NOT_AUTHENTICATED", "Please sign in with Google again.") from None
    with transaction() as session:
        token = create_token(sign_up_with_google(session, body, person["google_id"], person["email"]))
    set_token_cookie(response, token)
    response.delete_cookie(SIGNUP_COOKIE, path=COOKIE_PATH)
