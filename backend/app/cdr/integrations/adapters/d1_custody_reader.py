"""Read-only access to Developer 1's custody events and evidence metadata (C-06 / C-04 metadata).

D1 keeps a per-file hash chain of custody events (``custody_events``) and the original-file
record (``source_files``). D1 exposes them to D3 only through two read-only contract views in
``cdr_contract`` (D1 migration ``d5f2a7c9b310``): ``custody_events_v1`` and ``source_files_v1``;
the record-to-file link comes from the existing ``cdr_records_v1`` (c01.v1). This adapter reads
those three views and nothing else. It is enabled ONLY by configuration
(``D3_CUSTODY_READ_ENABLED=true`` plus ``D3_CUSTODY_DATABASE_URL``; see
``app.cdr.integrations.loader``).

One class serves three ports, all case-bound through ``CallerContext``:

* ``CustodyQuery.history``      custody events of one evidence item or of the whole case;
* ``EvidenceSource.get``        evidence metadata (the byte stream is NOT provided: ``open_stream``
                                always fails closed, D1 has no read-only stream yet, OPEN-16);
* ``record_provenance``         source file, row number and record reference of one record.

Properties (checked DB-free by ``tests/unit/test_d1_custody_reader.py``, and against an isolated
PostgreSQL by ``integration/s6b/test_s6b_custody_read_pg.py``):

* every statement lists its columns, selects from one ``cdr_contract`` view and filters on
  ``case_id`` as the FIRST predicate (bound parameter from the caller's case); no statement
  exists without it; every other value is a bound parameter;
* the connection is read-only (``default_transaction_read_only``, ``conn.read_only``), has a
  statement timeout, is rolled back and closed after each call, and the login should hold SELECT
  on the contract views only;
* the views never carry storage keys, client addresses or raw ``details`` (D1 allow-list); this
  adapter filters ``details_public`` again with its own allow-list and drops long or odd values;
* errors surface as ``SourceUnavailable`` / ``SourceTimeout`` with a fixed message and never carry
  the connection string, SQL text, parameters or driver messages (fail-closed, never an empty page
  for an unavailable store, never "not found" for an unavailable store).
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

import psycopg
from pydantic import SecretStr

from app.cdr.integrations.models import EventFilter, EventView
from app.cdr.integrations.sources import (
    MAX_PAGE_LIMIT,
    CallerContext,
    CallerContextError,
    Consistency,
    EvidenceStream,
    InvalidCursor,
    Page,
    PageRequest,
    SourceCapabilities,
    SourceTimeout,
    SourceUnavailable,
)

CUSTODY_VIEW = "cdr_contract.custody_events_v1"
EVIDENCE_VIEW = "cdr_contract.source_files_v1"
RECORD_VIEW = "cdr_contract.cdr_records_v1"
CUSTODY_SCHEMA = "c06.v1"
EVIDENCE_SCHEMA = "c04.v1"
SOURCE_MODULE = "D1"
TARGET_TYPE = "source_file"
MAX_CASE_ID_LENGTH = 200
FILTERS = frozenset({"time_range", "event_types", "target"})
EVENT_PREFIX = "intake."
D1_EVENT_TYPES = frozenset(
    {
        "received", "hash_computed", "stored", "processing_started", "processing_completed",
        "processing_failed", "integrity_verified", "integrity_failed",
    }
)  # fmt: skip
PUBLIC_DETAIL_KEYS = frozenset(
    {
        "algorithm", "size_bytes", "status", "attempt", "parser", "warnings", "total_rows",
        "accepted_rows", "rejected_rows", "duplicate_rows", "file_format", "format_source",
        "storage_backend",
    }
)  # fmt: skip
_NAMESPACE = uuid.UUID("5d0b6a52-6b0e-4a43-9d5e-5c06d1c057d1")
_SUBJECT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SAFE_TEXT = re.compile(r"^[A-Za-z0-9 ._:/-]{0,64}$")
_SCHEME = re.compile(r"^postgres(?:ql)?(?:\+psycopg)?://", re.IGNORECASE)

# Constants only; every value is a bound parameter.
_CUSTODY_SELECT = (
    "SELECT schema_version, event_id, source_file_id, case_id, sequence_number, event_type, "  # noqa: S608
    "occurred_at, actor_type, actor_id, sha256_observed, previous_event_hash, event_hash, "
    f"details_public FROM {CUSTODY_VIEW}"
)
_EVIDENCE_SELECT = (
    "SELECT schema_version, evidence_id, case_id, recorded_sha256, hash_algorithm, size_bytes, "  # noqa: S608
    f"received_at, media_type, import_id, original_filename FROM {EVIDENCE_VIEW}"
)
_RECORD_SELECT = (
    "SELECT record_id, case_id, source_record_ref, source_file_id, source_row_number, "  # noqa: S608
    f"source_file_name FROM {RECORD_VIEW}"
)

ConnectFn = Callable[..., Any]


def custody_sql(flt: EventFilter, *, evidence: bool, after: bool) -> str:
    """Statement for one custody page; the case predicate is always first and always present."""
    where = ["case_id = %(case_id)s"]
    if evidence:
        where.append("source_file_id = %(evidence_id)s::uuid")
    if flt.time_from is not None:
        where.append("occurred_at >= %(time_from)s")
    if flt.time_to is not None:
        where.append("occurred_at < %(time_to)s")
    if flt.event_types is not None:
        where.append("event_type = ANY(%(event_types)s)")
    if after:
        where.append("(occurred_at, event_id) > (%(after_ts)s, %(after_id)s::uuid)")
    clause = " AND ".join(where)
    return (  # noqa: S608 - constants and fixed predicates only; values are bound
        f"{_CUSTODY_SELECT} WHERE {clause} ORDER BY occurred_at, event_id LIMIT %(row_limit)s"
    )


EVIDENCE_SQL = (  # noqa: S608
    f"{_EVIDENCE_SELECT} WHERE case_id = %(case_id)s AND evidence_id = %(evidence_id)s::uuid LIMIT 1"
)
RECORD_SQL = (
    f"{_RECORD_SELECT} WHERE case_id = %(case_id)s AND record_id = %(record_id)s::uuid LIMIT 1"
)


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    if not 1 <= len(caller.case_id) <= MAX_CASE_ID_LENGTH:
        raise ValueError("a case id of 1-200 characters is required for every query")
    return caller


def _uuid_or_none(value: object) -> str | None:
    try:
        return str(uuid.UUID(str(value)))
    except (ValueError, AttributeError, TypeError):
        return None


def _encode_cursor(row: dict[str, Any]) -> str:
    raw = f"{row['occurred_at'].isoformat()}|{row['event_id']}".encode("ascii")
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _decode_cursor(cursor: str | None) -> tuple[datetime, str] | None:
    if cursor is None:
        return None
    try:
        text = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode("ascii")
        stamp, event_id = text.split("|")
        parsed = _uuid_or_none(event_id)
        if parsed is None:
            raise ValueError
        return datetime.fromisoformat(stamp), parsed
    except (ValueError, UnicodeError):
        raise InvalidCursor("cursor is malformed") from None


def _sha_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and _SHA256.fullmatch(value) else None


def _public_details(raw: object, exclusions: Counter[str]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    if not isinstance(raw, dict):
        return out
    for key, value in raw.items():
        if key not in PUBLIC_DETAIL_KEYS:
            exclusions["dropped.detail_key"] += 1
        elif isinstance(value, bool) or value is None:
            continue
        elif isinstance(value, int | float):
            out[key] = value
        elif isinstance(value, str) and _SAFE_TEXT.fullmatch(value):
            out[key] = value
        else:
            exclusions["dropped.detail_value"] += 1
    return out


def to_event(row: dict[str, Any], exclusions: Counter[str]) -> dict[str, Any]:
    """One D1 custody row as an ``EventView``-shaped event (platform envelope source)."""
    d1_type = str(row["event_type"])
    event_type = EVENT_PREFIX + d1_type
    if d1_type not in D1_EVENT_TYPES:
        exclusions["renamed.event_type"] += 1
        event_type = EVENT_PREFIX + "event"
    actor = row["actor_id"]
    if not isinstance(actor, str) or not _SUBJECT.fullmatch(actor):
        if isinstance(actor, str):
            exclusions["pseudonymised.actor"] += 1
            actor = "d1-" + hashlib.sha256(actor.encode("utf-8")).hexdigest()[:16]
        else:
            actor = "d1-system"
    outcome = "failure" if d1_type.endswith("_failed") else "success"
    details: dict[str, Any] = {
        "sequence_number": int(row["sequence_number"]),
        "event_hash": _sha_or_none(row["event_hash"]),
        "previous_event_hash": _sha_or_none(row["previous_event_hash"]),
        "sha256_observed": _sha_or_none(row["sha256_observed"]),
        "actor_type": row["actor_type"] if row["actor_type"] in ("user", "system") else None,
        "outcome": outcome,
    }
    details.update(_public_details(row["details_public"], exclusions))
    return {
        "schema_version": CUSTODY_SCHEMA,
        "event_id": str(row["event_id"]),
        "event_kind": "custody",
        "event_type": event_type,
        "occurred_at": row["occurred_at"].isoformat(),
        "source_module": SOURCE_MODULE,
        "actor": actor,
        "case_id": row["case_id"],
        "target": {"type": TARGET_TYPE, "id": str(row["source_file_id"])},
        "details": details,
    }


class D1CustodyEvidenceReader:
    """``CustodyQuery`` + ``EvidenceSource`` (metadata only) over D1's contract views."""

    def __init__(self, database_url: SecretStr, *, connect: ConnectFn | None = None) -> None:
        url = database_url.get_secret_value() if isinstance(database_url, SecretStr) else ""
        if not _SCHEME.match(url):
            raise ValueError("the custody source URL must be a postgresql:// URL")
        self._url = database_url
        self._connect = connect or psycopg.connect

    def __repr__(self) -> str:  # never show the URL
        return "D1CustodyEvidenceReader()"

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    # ------------------------------------------------------------------ CustodyQuery (C-06)
    def history(
        self,
        caller: CallerContext,
        evidence_ref: str | None,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]:
        caller = _require_caller(caller)
        evidence_id = None
        if evidence_ref is not None:
            evidence_id = _uuid_or_none(evidence_ref)
            if evidence_id is None:  # not a D1 evidence id: nothing of D1 can match
                return Page(items=(), next_cursor=None, consistency=Consistency.UNSPECIFIED)
        if event_filter.target_type is not None and event_filter.target_type != TARGET_TYPE:
            return Page(items=(), next_cursor=None, consistency=Consistency.UNSPECIFIED)
        after = _decode_cursor(page.cursor)
        params: dict[str, Any] = {"case_id": caller.case_id, "row_limit": page.limit + 1}
        if evidence_id is not None:
            params["evidence_id"] = evidence_id
        if event_filter.target_id is not None:
            target = _uuid_or_none(event_filter.target_id)
            if target is None or (evidence_id is not None and target != evidence_id):
                return Page(items=(), next_cursor=None, consistency=Consistency.UNSPECIFIED)
            evidence_id = params["evidence_id"] = target
        if event_filter.time_from is not None:
            params["time_from"] = event_filter.time_from
        if event_filter.time_to is not None:
            params["time_to"] = event_filter.time_to
        if event_filter.event_types is not None:
            params["event_types"] = [
                t[len(EVENT_PREFIX) :]
                for t in event_filter.event_types
                if t.startswith(EVENT_PREFIX)
            ]
        if after is not None:
            params["after_ts"], params["after_id"] = after
        sql = custody_sql(event_filter, evidence=evidence_id is not None, after=after is not None)
        rows = self._run(sql, params, timeout_seconds)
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

    # ------------------------------------------------------------------ EvidenceSource (C-04)
    def get(
        self, caller: CallerContext, evidence_id: str, *, timeout_seconds: float
    ) -> dict[str, Any] | None:
        """Evidence metadata of this case, or ``None`` (the gateway turns that into 404)."""
        caller = _require_caller(caller)
        evidence = _uuid_or_none(evidence_id)
        if evidence is None:
            return None
        rows = self._run(
            EVIDENCE_SQL, {"case_id": caller.case_id, "evidence_id": evidence}, timeout_seconds
        )
        if not rows:
            return None
        row = rows[0]
        media = row["media_type"]
        return {
            "schema_version": EVIDENCE_SCHEMA,
            "evidence_id": str(row["evidence_id"]),
            "case_id": row["case_id"],
            "recorded_sha256": row["recorded_sha256"],
            "hash_algorithm": row["hash_algorithm"],
            "size_bytes": int(row["size_bytes"]),
            "received_at": row["received_at"].isoformat(),
            "intake_ref": _uuid_or_none(row["import_id"]),
            "media_type": media
            if isinstance(media, str) and re.fullmatch(r"[a-z]+/[a-z0-9.+-]{1,64}", media)
            else None,
        }

    def open_stream(
        self, caller: CallerContext, evidence_id: str, *, chunk_size: int, timeout_seconds: float
    ) -> EvidenceStream:
        _require_caller(caller)
        raise SourceUnavailable("evidence bytes are not available from this source")

    # ------------------------------------------------------------------ provenance
    def record_provenance(
        self, caller: CallerContext, record_id: str, *, timeout_seconds: float
    ) -> dict[str, Any] | None:
        """Source file, row number and record reference of one record of this case."""
        caller = _require_caller(caller)
        record = _uuid_or_none(record_id)
        if record is None:
            return None
        rows = self._run(
            RECORD_SQL, {"case_id": caller.case_id, "record_id": record}, timeout_seconds
        )
        if not rows:
            return None
        row = rows[0]
        name = row["source_file_name"]
        ref = row["source_record_ref"]
        row_number = row["source_row_number"]
        return {
            "record_id": str(row["record_id"]),
            "case_id": row["case_id"],
            "evidence_id": _uuid_or_none(row["source_file_id"]),
            "source_file_name": name
            if isinstance(name, str) and _SAFE_TEXT.fullmatch(name[:64]) and len(name) <= 128
            else None,
            "source_row_number": row_number
            if isinstance(row_number, int) and not isinstance(row_number, bool) and row_number >= 1
            else None,
            "source_record_ref": ref
            if isinstance(ref, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,63}", ref)
            else None,
        }

    # ------------------------------------------------------------------ connection
    def _run(
        self, sql: str, params: dict[str, Any], timeout_seconds: float
    ) -> list[dict[str, Any]]:
        millis = max(1, int(timeout_seconds * 1000))
        conn = None
        try:
            conn = self._connect(
                self._url.get_secret_value(),
                connect_timeout=max(1, int(timeout_seconds)),
                application_name="d3-c06-custody-reader",
                options=(
                    "-c default_transaction_read_only=on "
                    f"-c statement_timeout={millis} "
                    f"-c idle_in_transaction_session_timeout={millis}"
                ),
            )
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(sql, params)
                names = [column.name for column in cur.description]
                return [dict(zip(names, record, strict=True)) for record in cur.fetchall()]
        except psycopg.errors.QueryCanceled:
            raise SourceTimeout("the custody source did not answer in time") from None
        except psycopg.Error:
            raise SourceUnavailable("the custody source is unavailable") from None
        finally:
            if conn is not None:
                try:
                    conn.rollback()  # read-only: never commit
                finally:
                    conn.close()


def build_d1_custody_reader(
    database_url: SecretStr, *, connect: ConnectFn | None = None
) -> D1CustodyEvidenceReader:
    return D1CustodyEvidenceReader(database_url, connect=connect)
