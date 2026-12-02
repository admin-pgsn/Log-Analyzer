"""Engine and session factory (synchronous SQLAlchemy 2.0 + psycopg 3).

D3-DESIGN: synchronous sessions are used for the API (FastAPI runs sync dependencies in a
thread pool) and for workers, so that an action and its outbox event always share one
database transaction.
"""

from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.core.location_config import Settings


def create_db_engine(url: str) -> Engine:
    return create_engine(url, pool_pre_ping=True)


def engine_from_settings(settings: Settings) -> Engine:
    if settings.database_url is None:
        raise RuntimeError("D3_DATABASE_URL is not configured")
    return create_db_engine(settings.database_url.get_secret_value())


def make_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
