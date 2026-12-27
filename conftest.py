"""Points the whole app at the test database before any test imports app.db."""

import os

import pytest
from sqlalchemy import make_url

# Set before app.config loads, so the tests do not depend on these values in .env.
os.environ |= {
    "JWT_SECRET": "only-for-tests-" + "x" * 64,
    "COOKIE_SECURE": "false",
    "EVAL_TOKENS_ENABLED": "true",
    "SIMULATOR_ENABLED": "false",
    "GEMINI_API_KEY": "",  # so that no test can ever call Google
}

from app.config import settings


def database_location(url: str) -> tuple:
    """Where a URL points, ignoring driver, user and password."""
    parsed = make_url(url)
    host = "localhost" if parsed.host in (None, "127.0.0.1", "::1") else parsed.host
    return host, parsed.port or 5432, parsed.database


def check_test_database(database_url: str, test_database_url: str | None) -> None:
    if not test_database_url:
        pytest.exit("TEST_DATABASE_URL is not set, refusing to run.", returncode=1)
    if database_location(test_database_url) == database_location(database_url):
        pytest.exit("TEST_DATABASE_URL equals DATABASE_URL, refusing to run.", returncode=1)


check_test_database(settings.database_url, settings.test_database_url)
settings.database_url = settings.test_database_url


@pytest.fixture(scope="session")
def seeded_db():
    """Rebuild the schema from scratch and load the dataset."""
    from sqlalchemy.schema import DropSchema

    from app.db import transaction
    from app.models import SCHEMA
    from app.seed import seed

    with transaction() as session:
        session.execute(DropSchema(SCHEMA, cascade=True, if_exists=True))
    seed()
