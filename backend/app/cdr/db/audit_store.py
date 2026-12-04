"""Shared audit store adapter (S6-B, approved decision 2).

In ``CDR_SOURCE=c01_view`` mode Developer 2 reads Developer 1's database through a read-only login
and must not write to, or depend on, any Developer 1 table. Audit events therefore go to a
separate shared audit database configured with ``AUDIT_DB_*``. The store keeps the same
``audit_events`` columns; its DDL (``database/shared_audit/001_audit_events.sql``) makes events
append-only and grants the writer INSERT/SELECT only.

Failure-closed: any problem connecting to or writing in the store raises, so the request fails
and no analytical result is returned (see ``audit_service``). Legacy mode keeps using the request
connection (Developer 2's own database).
"""

import logging
import time
import weakref
from collections.abc import Iterator
from contextlib import contextmanager

import psycopg

from app.cdr.core import analytics_env as env
from app.cdr.core.analytics_config import ConfigurationError, get_settings
from app.cdr.db import pooling

logger = logging.getLogger("cdr.audit")

REQUIRED = ("AUDIT_DB_NAME", "AUDIT_DB_USER", "AUDIT_DB_PASSWORD")

# Opening a connection can stall for a few seconds when the database host is under I/O or memory pressure (seen on the
# isolated Docker stack as psycopg ConnectionTimeout). Only the *connect* is retried - nothing has been written yet, so a
# retry cannot duplicate an event - and when every attempt fails the error is raised (fail-closed), never swallowed.
DEFAULT_CONNECT_TIMEOUT = 10
DEFAULT_CONNECT_ATTEMPTS = 3
RETRY_PAUSE_SECONDS = 0.5


def shared_store_enabled() -> bool:
    return get_settings().cdr_source == "c01_view"


def validate_configuration() -> None:
    """Raise ConfigurationError when view mode has no usable, separate audit store."""
    missing = [name for name in REQUIRED if not env.getenv(name)]
    if missing:
        raise ConfigurationError(
            "CDR_SOURCE=c01_view requires a shared audit store; missing " + ", ".join(missing)
        )
    host = env.getenv("AUDIT_DB_HOST") or env.getenv("DB_HOST", "localhost")
    port = env.getenv("AUDIT_DB_PORT") or env.getenv("DB_PORT", "5433")
    if (host, port, env.require("AUDIT_DB_NAME")) == (
        env.getenv("DB_HOST", "localhost"), env.getenv("DB_PORT", "5433"), env.getenv("DB_NAME", "cdr_investigation")
    ):
        # Same database. Allowed only when the host names the schema of each (single-database deployment). They may be the
        # one CDR schema ("cdr"): the audit store is then its own tables of that schema (audit_events, analysis_custody_events,
        # number_label_events), which hold no CDR data and which no login may update or delete from; the login that reads the
        # CDR data cannot rewrite them. Without both names it still fails closed.
        audit_schema, data_schema = env.getenv("AUDIT_DB_SCHEMA", "").strip(), env.getenv("DB_SCHEMA", "").strip()
        if not audit_schema or not data_schema:
            raise ConfigurationError(
                "The audit store must not be the database that holds the CDR view unless the host names the schema of each: "
                "set AUDIT_DB_SCHEMA and DB_SCHEMA."
            )


def _connect_once() -> psycopg.Connection:
    return psycopg.connect(
        host=env.getenv("AUDIT_DB_HOST") or env.getenv("DB_HOST", "localhost"),
        port=int(env.getenv("AUDIT_DB_PORT") or env.getenv("DB_PORT", "5433")),
        dbname=env.require("AUDIT_DB_NAME"),
        user=env.require("AUDIT_DB_USER"),
        password=env.require("AUDIT_DB_PASSWORD"),
        connect_timeout=int(env.getenv("AUDIT_DB_CONNECT_TIMEOUT", str(DEFAULT_CONNECT_TIMEOUT))),
        sslmode=env.getenv("DB_SSLMODE", "prefer"),
        options=env.getenv("AUDIT_DB_OPTIONS") or None,
    )


def connect_audit() -> psycopg.Connection:
    """Open a *verified* connection to the audit store, or raise.

    Retries only ``ConnectionTimeout`` (a stalled connection set-up); authentication, permission and
    configuration errors are raised at once. After the last attempt the timeout is re-raised.
    """
    validate_configuration()
    attempts = max(1, int(env.getenv("AUDIT_DB_CONNECT_ATTEMPTS", str(DEFAULT_CONNECT_ATTEMPTS))))
    for attempt in range(1, attempts + 1):
        try:
            conn = _connect_once()
            break
        except psycopg.errors.ConnectionTimeout:
            logger.warning("audit store connect timed out (attempt %s/%s)", attempt, attempts)
            if attempt == attempts:
                raise
            time.sleep(RETRY_PAUSE_SECONDS * attempt)
    try:
        conn.execute("SELECT 1")  # proves the session is usable before the analytics query runs
        conn.commit()
    except Exception:
        conn.close()
        raise
    return conn


# Audit connections opened at the start of a request (see ``preopen``), keyed by that request's database connection.
_PREOPENED: "weakref.WeakKeyDictionary[psycopg.Connection, psycopg.Connection]" = weakref.WeakKeyDictionary()
_POOLED: "weakref.WeakSet[psycopg.Connection]" = weakref.WeakSet()  # connections that must go back to the pool


def _audit_kwargs() -> dict:
    return dict(
        host=env.getenv("AUDIT_DB_HOST") or env.getenv("DB_HOST", "localhost"),
        port=int(env.getenv("AUDIT_DB_PORT") or env.getenv("DB_PORT", "5433")),
        dbname=env.require("AUDIT_DB_NAME"),
        user=env.require("AUDIT_DB_USER"),
        password=env.require("AUDIT_DB_PASSWORD"),
        connect_timeout=int(env.getenv("AUDIT_DB_CONNECT_TIMEOUT", str(DEFAULT_CONNECT_TIMEOUT))),
        sslmode=env.getenv("DB_SSLMODE", "prefer"),
        options=env.getenv("AUDIT_DB_OPTIONS") or None,
    )


def _checkout() -> psycopg.Connection:
    """A healthy audit connection: lent by the pool (DB_POOL_MAX > 0, checked when lent out) or opened and verified now.
    Either way an unreachable / unhealthy store raises, so the request fails closed."""
    if pooling.enabled():
        validate_configuration()
        conn = pooling.get_pool("audit", _audit_kwargs()).getconn()
        _POOLED.add(conn)
        return conn
    return connect_audit()


def _checkin(conn: psycopg.Connection) -> None:
    if conn in _POOLED:
        _POOLED.discard(conn)
        pooling.get_pool("audit", _audit_kwargs()).putconn(conn)
    else:
        conn.close()


def preopen(request_conn: psycopg.Connection) -> None:
    """Get the audit connection BEFORE the analytics query runs (view mode only).

    Raises when the store is unreachable, so the request fails before any analytical result exists.
    """
    if shared_store_enabled():
        _PREOPENED[request_conn] = _checkout()


def release(request_conn: psycopg.Connection) -> None:
    """Give back an audit connection that was pre-opened but not used (e.g. the request failed first)."""
    unused = _PREOPENED.pop(request_conn, None)
    if unused is not None:
        unused.rollback()
        _checkin(unused)


@contextmanager
def audit_connection(request_conn: psycopg.Connection) -> Iterator[psycopg.Connection]:
    """The connection audit events are written to / read from. Commits on success."""
    if not shared_store_enabled():
        yield request_conn
        request_conn.commit()
        return
    conn = _PREOPENED.pop(request_conn, None) or _checkout()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        _checkin(conn)
