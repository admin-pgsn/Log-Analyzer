from collections.abc import Iterator

import psycopg

from app.cdr.core import analytics_env as env
from app.cdr.db import audit_store, pooling


def get_connection():
    return psycopg.connect(
        host=env.getenv("DB_HOST", "localhost"),
        port=int(env.getenv("DB_PORT", "5433")),
        dbname=env.getenv("DB_NAME", "cdr_investigation"),
        user=env.getenv("DB_USER", "postgres"),
        password=env.getenv("DB_PASSWORD"),
        sslmode=env.getenv("DB_SSLMODE", "prefer"),
    )


def _connect_kwargs() -> dict:
    return dict(
        host=env.getenv("DB_HOST", "localhost"),
        port=int(env.getenv("DB_PORT", "5433")),
        dbname=env.getenv("DB_NAME", "cdr_investigation"),
        user=env.getenv("DB_USER", "postgres"),
        password=env.getenv("DB_PASSWORD"),
        connect_timeout=int(env.getenv("DB_CONNECT_TIMEOUT", "15")),
        sslmode=env.getenv("DB_SSLMODE", "prefer"),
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
