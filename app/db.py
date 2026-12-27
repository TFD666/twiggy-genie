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
    # The Supabase session pooler allows about 15 connections in total. During a deploy the
    # old and the new version run together, so each may use only a few:
    # 4 here and 3 for the chat checkpoints in app/chat.py.
    pool_size=4,
    max_overflow=0,
    pool_pre_ping=True,  # the pooler closes idle connections
    hide_parameters=True,  # keeps password hashes and confirmation ids out of logged errors
)
SessionLocal = sessionmaker(engine)


@contextmanager
def transaction() -> Iterator[Session]:
    """Yield a session. Commit on success, roll back on any error."""
    with SessionLocal.begin() as session:
        yield session
