import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
from dotenv import load_dotenv

from app import audit_store, pooling

# Load the .env file from the backend folder
env_path = Path(__file__).resolve().parents[1] / ".env"
load_dotenv(env_path)


def get_connection():
    return psycopg.connect(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5433")),
        dbname=os.getenv("DB_NAME", "cdr_investigation"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
    )


def _connect_kwargs() -> dict:
    return dict(
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "5433")),
        dbname=os.getenv("DB_NAME", "cdr_investigation"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD"),
        connect_timeout=int(os.getenv("DB_CONNECT_TIMEOUT", "15")),
    )


def get_db() -> Iterator[psycopg.Connection]:
    """FastAPI dependency: one connection per request.

    The connection is committed when the request finishes without error
    (audit events are written on it) and rolled back otherwise. With ``DB_POOL_MAX`` > 0 the
    connection is lent by a pool (see app/pooling.py) and returned to it instead of being closed.
    """
    pool = pooling.get_pool("cdr", _connect_kwargs()) if pooling.enabled() else None
    conn = pool.getconn() if pool else get_connection()
    try:
        # View mode: open + verify the shared audit store first, so an unhealthy store fails the request
        # up front (fail-closed) instead of after the analytics query has already run.
        audit_store.preopen(conn)
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        audit_store.release(conn)
        if pool:
            pool.putconn(conn)
        else:
            conn.close()
