"""Database engine construction and connectivity checks."""
from __future__ import annotations

import os

from sqlalchemy import Engine, create_engine, text

from app.ipdr.config import Settings


def _connect_args(settings: Settings) -> dict:
    args: dict = {"connect_timeout": settings.DB_CONNECT_TIMEOUT_S}
    if os.environ.get("KH_DB_USER", "").strip() and os.environ.get("KH_DB_PASSWORD"):
        # One login for the whole application: IPDR's tables are found through the search_path its own login had.
        args["options"] = f"-c search_path={os.environ.get('IPDR_DB_SCHEMA', '').strip() or 'ipdr'},public"
    return args


def build_engine(settings: Settings) -> Engine:
    return create_engine(
        settings.database_url(),
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=5,
        connect_args=_connect_args(settings),
    )


def fetch_server_version(engine: Engine) -> str:
    """Run a real query against PostgreSQL and return its server version (e.g. '18.4')."""
    with engine.connect() as conn:
        return conn.execute(text("SHOW server_version")).scalar_one()
