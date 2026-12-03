"""Database engine and session handling."""

from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from functools import lru_cache

from sqlalchemy import Engine, create_engine, text
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    return create_engine(
        settings.database_url.get_secret_value(),
        pool_pre_ping=True,  # drop dead connections instead of failing a request
        connect_args={"connect_timeout": 3},  # fail fast, don't hang the kitchen screen
    )


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed."""
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()


def ping_database() -> bool:
    """Return True if the database answers a trivial query."""
    with get_engine().connect() as conn:
        conn.execute(text("SELECT 1"))
    return True


SessionFactory = Callable[[], AbstractContextManager[Session]]


@contextmanager
def _short_session() -> Iterator[Session]:
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()


def get_session_factory() -> SessionFactory:
    """FastAPI dependency for long-lived handlers (WebSockets): open a short session
    per check instead of holding one database connection for hours."""
    return _short_session
