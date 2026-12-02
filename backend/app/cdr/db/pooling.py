"""Opt-in pooled database connections (``DB_POOL_MAX`` > 0; off by default).

Why: every request used to open one NEW connection to the CDR database and one to the shared audit store. On a host whose
Docker port-forward / disk stalls, a burst of new connections (a page makes 5-10 calls at once) can stall for ~30 s and the
requests time out. A pool opens its connections once (in the background, one after another), hands them out per request,
checks each one when it is lent out (``check_connection``) and replaces a dead one. A request still FAILS (PoolTimeout,
an OperationalError -> HTTP 503) when no healthy connection is available within ``DB_POOL_TIMEOUT`` seconds: nothing is
answered without a working connection, and audit writing stays fail-closed.
"""

from __future__ import annotations

import threading
from typing import Any

from psycopg_pool import ConnectionPool

from app.cdr.core import analytics_env as env

_LOCK = threading.Lock()
_POOLS: dict[str, ConnectionPool] = {}


def enabled() -> bool:
    return int(env.getenv("DB_POOL_MAX", "0") or 0) > 0


def get_pool(name: str, conninfo_kwargs: dict[str, Any]) -> ConnectionPool:
    """The named pool, created on first use. ``conninfo_kwargs`` are the psycopg connect() keyword arguments."""
    with _LOCK:
        pool = _POOLS.get(name)
        if pool is None:
            max_size = int(env.require("DB_POOL_MAX"))
            min_size = max(1, min(int(env.getenv("DB_POOL_MIN", "4")), max_size))
            pool = ConnectionPool(
                kwargs=conninfo_kwargs, min_size=min_size, max_size=max_size,
                timeout=float(env.getenv("DB_POOL_TIMEOUT", "30")),
                max_idle=3600, max_lifetime=3600, check=ConnectionPool.check_connection,
                name=f"cdr-{name}", open=True,
            )
            _POOLS[name] = pool
        return pool


def close_all() -> None:
    with _LOCK:
        for pool in _POOLS.values():
            pool.close()
        _POOLS.clear()
