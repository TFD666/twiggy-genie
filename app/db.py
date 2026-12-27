from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.config import settings

# The Supabase pooler can switch server connections between transactions,
# which breaks prepared statements, so they are turned off.
engine = create_engine(
    settings.database_url,
    connect_args={"prepare_threshold": None},
    hide_parameters=True,  # keeps password hashes and confirmation ids out of logged errors
)
SessionLocal = sessionmaker(engine)


@contextmanager
def transaction() -> Iterator[Session]:
    """Yield a session. Commit on success, roll back on any error."""
    with SessionLocal.begin() as session:
        yield session
