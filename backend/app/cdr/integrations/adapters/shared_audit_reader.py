"""Read-only reader of the shared audit store for ``AuditQuery`` (C-05, S6-B).

Developer 2 writes its audit events (search, analytics, access denials) to a shared audit database
(``audit_events``, see ``CDR_Investigation_System/database/shared_audit``). This adapter lets D3's
``GET /cases/{case_id}/audit`` read them. Enabled ONLY by explicit configuration
(``D3_AUDIT_READ_ENABLED=true`` plus ``D3_AUDIT_DATABASE_URL``; see ``app.cdr.integrations.loader``).

Properties (checked DB-free by ``tests/unit/test_shared_audit_reader.py``):

* every statement selects an explicit column list from ``audit_events`` ONLY and filters on
  ``case_id`` (a bound parameter taken from the caller's case); there is no query without it;
* the login should hold SELECT on ``audit_events`` and nothing else; the connection is read-only,
  has a statement timeout, is closed after each call and is never committed;
* the store is a different source than the CDR view: D3 never needs write access to it;
* identifiers never leave the store: ``parameters`` (search terms) are NOT returned, only the
  parameter NAMES; the client IP is not returned; an analyst id that is not a valid subject
  reference is replaced by a one-way pseudonym (counted in ``exclusions``);
* errors surface as ``SourceUnavailable`` / ``SourceTimeout`` with a fixed message and never
  carry the connection string, SQL text, parameters or driver messages (fail-closed, never an
  empty page for an unavailable store).
"""

from __future__ import annotations

import base64
import hashlib
import re
import uuid
from collections import Counter
from collections.abc import Callable
from datetime import datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import psycopg
from pydantic import SecretStr

from app.cdr.integrations.models import EventFilter, EventView
from app.cdr.integrations.sources import (
    MAX_PAGE_LIMIT,
    CallerContext,
    CallerContextError,
    Consistency,
    InvalidCursor,
    Page,
    PageRequest,
    SourceCapabilities,
    SourceTimeout,
    SourceUnavailable,
)

TABLE = "audit_events"
SCHEMA_VERSION = "c05.v0"
SOURCE_MODULE = "D2"
TARGET_TYPE = "api_resource"
MAX_CASE_ID_LENGTH = 200
FILTERS = frozenset({"time_range", "event_types", "target"})
_NAMESPACE = uuid.UUID("5d0b6a52-6b0e-4a43-9d5e-5c05a0d170c5")
_SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")
_EVENT_TYPE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")
_PARAM_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
_SCHEME = re.compile(r"^postgres(?:ql)?(?:\+psycopg)?://", re.IGNORECASE)

# Constants only; every value is a bound parameter.
_SELECT = (  # noqa: S608
    "SELECT event_id, occurred_at, analyst_id, auth_mode, case_id, action_type, resource, "
    f"parameters, result_count, outcome FROM {TABLE}"
)
_ORDER = "ORDER BY occurred_at, event_id"

ConnectFn = Callable[..., Any]


def build_sql(flt: EventFilter, after: tuple[datetime, int] | None) -> str:
    """Statement for one page; the case predicate is always first and always present."""
    where = ["case_id = %(case_id)s"]
    if flt.time_from is not None:
        where.append("occurred_at >= %(time_from)s")
    if flt.time_to is not None:
        where.append("occurred_at < %(time_to)s")
    if flt.event_types is not None:
        where.append("action_type = ANY(%(event_types)s)")
    if flt.target_id is not None:
        where.append("resource = %(resource)s")
    if after is not None:
        where.append("(occurred_at, event_id) > (%(after_ts)s, %(after_id)s)")
    return f"{_SELECT} WHERE {' AND '.join(where)} {_ORDER} LIMIT %(row_limit)s"  # noqa: S608


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    return caller


def _encode_cursor(row: dict[str, Any]) -> str:
    raw = f"{row['occurred_at'].isoformat()}|{row['event_id']}".encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> tuple[datetime, int] | None:
    if cursor is None:
        return None
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        stamp, event_id = text.split("|")
        return datetime.fromisoformat(stamp), int(event_id)
    except (ValueError, UnicodeError):
        raise InvalidCursor("cursor is malformed") from None


def _target_id(resource: str) -> str:
    """'/api/cdr/search' -> 'api:cdr:search' (valid RefId; reversible for plain paths)."""
    safe = re.sub(r"[^A-Za-z0-9._:-]", "_", resource.strip("/").replace("/", ":"))[:64] or "root"
    return safe if safe[0].isalnum() else "r" + safe[:63]


def _resource_of(target_id: str) -> str:
    return "/" + target_id.replace(":", "/")


def to_event(row: dict[str, Any], exclusions: Counter[str]) -> dict[str, Any]:
    analyst = str(row["analyst_id"])
    if not _SUBJECT.fullmatch(analyst):
        exclusions["pseudonymised.actor"] += 1
        analyst = "d2-" + hashlib.sha256(analyst.encode("utf-8")).hexdigest()[:16]
    params = row["parameters"] if isinstance(row["parameters"], dict) else {}
    names = sorted(k for k in params if isinstance(k, str) and _PARAM_NAME.fullmatch(k))
    action = str(row["action_type"])
    if not _EVENT_TYPE.fullmatch(action):
        exclusions["renamed.event_type"] += 1
        action = "d2.event"
    return {
        "schema_version": SCHEMA_VERSION,
        "event_id": str(uuid.uuid5(_NAMESPACE, f"d2-audit:{row['event_id']}")),
        "event_kind": "audit",
        "event_type": action,
        "occurred_at": row["occurred_at"].isoformat(),
        "source_module": SOURCE_MODULE,
        "actor": analyst,
        "case_id": row["case_id"],
        "target": {"type": TARGET_TYPE, "id": _target_id(str(row["resource"]))},
        "details": {
            "outcome": row["outcome"],
            "auth_mode": row["auth_mode"],
            "result_count": row["result_count"],
            "parameter_names": names,
        },
    }


class SharedAuditStoreQuery:
    """``AuditQuery`` over a short-lived read-only psycopg connection per call."""

    def __init__(self, database_url: SecretStr, *, connect: ConnectFn | None = None) -> None:
        url = database_url.get_secret_value() if isinstance(database_url, SecretStr) else ""
        if not _SCHEME.match(url):
            raise ValueError("the audit store URL must be a postgresql:// URL")
        self._url = database_url
        self._connect = connect or psycopg.connect

    def __repr__(self) -> str:  # never show the URL
        return "SharedAuditStoreQuery()"

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    def query(
        self,
        caller: CallerContext,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]:
        caller = _require_caller(caller)
        case_id = caller.case_id
        if not isinstance(case_id, str) or not 1 <= len(case_id) <= MAX_CASE_ID_LENGTH:
            raise ValueError("a case id of 1-200 characters is required for every query")
        if event_filter.target_type is not None and event_filter.target_type != TARGET_TYPE:
            return Page(items=(), next_cursor=None, consistency=Consistency.UNSPECIFIED)
        after = _decode_cursor(page.cursor)
        params: dict[str, Any] = {"case_id": case_id, "row_limit": page.limit + 1}
        if event_filter.time_from is not None:
            params["time_from"] = event_filter.time_from
        if event_filter.time_to is not None:
            params["time_to"] = event_filter.time_to
        if event_filter.event_types is not None:
            params["event_types"] = list(event_filter.event_types)
        if event_filter.target_id is not None:
            params["resource"] = _resource_of(event_filter.target_id)
        if after is not None:
            params["after_ts"], params["after_id"] = after
        rows = self._run(build_sql(event_filter, after), params, timeout_seconds)
        has_more = len(rows) > page.limit
        rows = rows[: page.limit]
        exclusions: Counter[str] = Counter()
        items = tuple(to_event(r, exclusions) for r in rows)
        return Page(
            items=items,  # type: ignore[arg-type]  # validated into EventView by the gateway
            next_cursor=_encode_cursor(rows[-1]) if has_more and rows else None,
            consistency=Consistency.UNSPECIFIED,
            exclusions=dict(exclusions),
        )

    def _run(self, sql: str, params: dict[str, Any], timeout_seconds: float) -> list[dict[str, Any]]:
        millis = max(1, int(timeout_seconds * 1000))
        conn = None
        try:
            url = self._url.get_secret_value()
            # Options carried in the URL (the search_path of the one login of the whole application, which names the audit
            # schema) are kept: an `options` argument replaces the URL's, it does not add to it.
            url_options = parse_qs(urlsplit(url).query).get("options", [""])[0].strip()
            conn = self._connect(
                url,
                connect_timeout=max(1, int(timeout_seconds)),
                application_name="d3-c05-audit-reader",
                options=(
                    "-c default_transaction_read_only=on "
                    f"-c statement_timeout={millis} "
                    f"-c idle_in_transaction_session_timeout={millis}"
                    + (f" {url_options}" if url_options else "")
                ),
            )
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(sql, params)
                names = [column.name for column in cur.description]
                return [dict(zip(names, record, strict=True)) for record in cur.fetchall()]
        except psycopg.errors.QueryCanceled:
            raise SourceTimeout("the audit store did not answer in time") from None
        except psycopg.Error:
            raise SourceUnavailable("the audit store is unavailable") from None
        finally:
            if conn is not None:
                try:
                    conn.rollback()  # read-only: never commit
                finally:
                    conn.close()


def build_shared_audit_query(
    database_url: SecretStr, *, connect: ConnectFn | None = None
) -> SharedAuditStoreQuery:
    return SharedAuditStoreQuery(database_url, connect=connect)
