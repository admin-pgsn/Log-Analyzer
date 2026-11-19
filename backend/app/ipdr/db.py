"""Database engine construction and connectivity checks."""
from __future__ import annotations

from sqlalchemy import Engine, create_engine, text

from app.ipdr.config import Settings


def build_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args={"connect_timeout": settings.DB_CONNECT_TIMEOUT_S},
    )


def fetch_server_version(engine: Engine) -> str:
    """Run a real query against PostgreSQL and return its server version (e.g. '18.4')."""
    with engine.connect() as conn:
        return conn.execute(text("SHOW server_version")).scalar_one()
