"""Passwords and tokens. Free of FastAPI, because the MCP server reuses verify_token."""

import re
import secrets
from datetime import UTC, datetime, timedelta
from uuid import UUID

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import VerifyMismatchError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db import transaction
from app.errors import CommerceError
from app.models import User
from app.rate_limit import RateLimiter

ALGORITHM = "HS256"
ISSUER = AUDIENCE = "twiggy"
TOKEN_LIFETIME = timedelta(days=7)
EVAL_TOKEN_LIFETIME = timedelta(hours=24)

login_limiter = RateLimiter(limit=10)  # failed logins a minute, per email

_hasher = PasswordHasher()
# Checked when there is no real hash, so a missing account takes as long as a wrong password.
_DUMMY_HASH = _hasher.hash(secrets.token_urlsafe())


def normalize_email(text: str) -> str:
    email = text.strip().lower()
    if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
        raise CommerceError("INVALID_EMAIL", "Please enter a valid email address.")
    return email


def hash_password(password: str) -> str:
    if not 8 <= len(password) <= 128:
        raise CommerceError("INVALID_PASSWORD", "The password must be 8 to 128 characters long.")
    return _hasher.hash(password)


def login(session: Session, email: str, password: str) -> User:
    """Return the user, or raise the same error whether the email or the password is wrong."""
    email = email.strip().lower()
    login_limiter.hit(email)  # counted first, so parallel guesses cannot slip past the limit
    user = session.scalar(select(User).where(User.email == email))
    password_hash = user.password_hash if user else None  # eval users have none
    try:
        _hasher.verify(password_hash or _DUMMY_HASH, password)
    except VerifyMismatchError:
        password_hash = None
    if user is None or password_hash is None:
        raise CommerceError("INVALID_LOGIN", "The email or password is incorrect.")
    login_limiter.undo(email)
    return user


def create_token(user: User) -> str:
    now = datetime.now(UTC)
    claims = {
        "sub": str(user.id),
        "iat": now,
        "exp": now + (EVAL_TOKEN_LIFETIME if user.is_eval else TOKEN_LIFETIME),
        "iss": ISSUER,
        "aud": AUDIENCE,
    }
    return jwt.encode(claims, settings.jwt_secret, algorithm=ALGORITHM)


def verify_token(token: str) -> UUID:
    """Return the user id if the token is valid and the user still exists."""
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret,
            algorithms=[ALGORITHM],
            issuer=ISSUER,
            audience=AUDIENCE,
            options={"require": ["sub", "iat", "exp", "iss", "aud"]},
        )
        user_id = UUID(claims["sub"])
    except (jwt.PyJWTError, ValueError):
        user_id = None
    if user_id is not None:
        with transaction() as session:
            user_id = session.scalar(select(User.id).where(User.id == user_id))
    if user_id is None:
        raise CommerceError("NOT_AUTHENTICATED", "Please log in.")
    return user_id
