"""Database engine and session management.

The engine is created lazily on first use so that importing the application
(e.g. in unit tests or tooling) does not require database credentials.
"""

from collections.abc import Iterator
from functools import lru_cache

from sqlalchemy import URL, Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import NullPool

from app.cdr.core.config import Settings, get_settings

APPLICATION_NAME = "cdr-import-service"


def build_engine(settings: Settings, *, pooled: bool = True, url: URL | None = None) -> Engine:
    """Create an engine for the configured database.

    `pooled=False` uses NullPool (no persistent connections), which suits
    short-lived processes such as Alembic migrations. `url` overrides the
    application URL (used for the migration login).
    """
    url = url or settings.database_url
    connect_args = {
        "sslmode": settings.db_sslmode,
        "connect_timeout": settings.db_connect_timeout,
        "application_name": APPLICATION_NAME,
        # timestamptz values come back in UTC regardless of the server's TimeZone setting,
        # so API timestamps are consistent (e.g. timestamp_utc is rendered with "Z").
        "options": "-c TimeZone=UTC" + (f" {settings.db_options}" if settings.db_options else ""),
    }
    if not pooled:
        return create_engine(
            url,
            poolclass=NullPool,
            echo=settings.db_echo,
            connect_args=connect_args,
        )
    return create_engine(
        url,
        pool_pre_ping=True,
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout,
        pool_recycle=settings.db_pool_recycle,
        echo=settings.db_echo,
        connect_args=connect_args,
    )


@lru_cache
def get_engine() -> Engine:
    """Return the process-wide engine (created on first call)."""
    return build_engine(get_settings())


@lru_cache
def get_sessionmaker() -> sessionmaker[Session]:
    return sessionmaker(bind=get_engine(), autoflush=False, expire_on_commit=False)


def get_db() -> Iterator[Session]:
    """FastAPI dependency: one session per request, always closed afterwards.

    Transactions are committed explicitly by the service layer; anything left
    uncommitted is rolled back when the session closes.
    """
    session = get_sessionmaker()()
    try:
        yield session
    finally:
        session.close()
