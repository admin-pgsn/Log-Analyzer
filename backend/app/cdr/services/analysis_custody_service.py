"""Chain of custody for searches, analyses, exports and analyst labels (CDR search part).

Every audited action on a case's records (see ``CUSTODY_ACTIONS``) also appends one event to that case's hash chain in the
audit store, in the SAME transaction as its audit event. Each event's ``event_hash`` is the SHA-256 of a canonical JSON
payload holding the event's content and the previous event's hash, so changing, removing or reordering an event breaks the
verification of every later one (the table is also append-only in the database: ``003_analysis_custody_chain.sql``).

What an event records: who (analyst), what (action and resource), when, a hash of the parameters that were asked, how many
results came back, the outcome, the audit event it belongs to and - for a report or export - the SHA-256 of the file
released. It records no record content.

The file-level chain of custody of imported evidence (``custody_service``) is separate and unchanged.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Any

import psycopg
from psycopg import errors
from psycopg.rows import dict_row

from app.cdr.security.hashing import sha256_json

logger = logging.getLogger("cdr.custody")

HASH_PAYLOAD_VERSION = 1  # bump if the payload layout changes, so older chains stay verifiable

# The audited actions that are part of the chain of custody. Views of the audit trail, the case list and refused requests are not.
CUSTODY_ACTIONS = frozenset({
    "cdr.search", "cdr.record.access", "cdr.export",
    "analytics.graph", "analytics.links", "analytics.frequency", "analytics.summary", "analytics.top_contacts",
    "analytics.common_contacts", "analytics.behaviour", "analytics.device_associations",
    "analytics.communication_anomalies", "analytics.merge",
    "report.export", "label.set", "label.clear",
})


def _stamp(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def event_hash(event: dict[str, Any]) -> str:
    """SHA-256 of one event's canonical payload (its content plus the previous event's hash)."""
    return sha256_json({
        "v": HASH_PAYLOAD_VERSION,
        "case_id": event["case_id"],
        "sequence_number": event["sequence_number"],
        "occurred_at": _stamp(event["occurred_at"]),
        "action_type": event["action_type"],
        "analyst_id": event["analyst_id"],
        "auth_mode": event["auth_mode"],
        "resource": event["resource"],
        "parameters_sha256": event["parameters_sha256"],
        "output_sha256": event["output_sha256"],
        "result_count": event["result_count"],
        "outcome": event["outcome"],
        "audit_event_id": event["audit_event_id"],
        "previous_event_hash": event["previous_event_hash"],
    })


def append(
    store: psycopg.Connection,
    *,
    case_id: str | None,
    action_type: str,
    analyst_id: str,
    auth_mode: str,
    resource: str,
    parameters: dict[str, Any],
    result_count: int | None,
    outcome: str,
    audit_event_id: int | None,
) -> bool:
    """Append one event to the case's chain, inside the caller's transaction. Returns False when nothing was written.

    Not written for an action outside ``CUSTODY_ACTIONS`` or a request without a case. When the chain table does not exist
    yet (the audit store is still being provisioned, or an older store without ``003``), the event is skipped with a
    warning: it runs in a savepoint, so the audit event written just before it is never lost.
    """
    if action_type not in CUSTODY_ACTIONS or not case_id:
        return False
    output = parameters.get("sha256")
    try:
        with store.transaction():  # a savepoint: a failure here does not abort the audit event's transaction
            with store.cursor(row_factory=dict_row) as cur:
                # One writer at a time per case, so two requests cannot take the same sequence number.
                cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", ("analysis_custody:" + case_id,))
                cur.execute(
                    "SELECT sequence_number, event_hash FROM analysis_custody_events "
                    "WHERE case_id = %s ORDER BY sequence_number DESC LIMIT 1", (case_id,))
                last = cur.fetchone()
                event = {
                    "case_id": case_id,
                    "sequence_number": (last["sequence_number"] + 1) if last else 1,
                    "occurred_at": datetime.now(UTC),
                    "action_type": action_type,
                    "analyst_id": analyst_id,
                    "auth_mode": auth_mode,
                    "resource": resource,
                    "parameters_sha256": sha256_json(parameters),
                    "output_sha256": output if isinstance(output, str) and len(output) == 64 else None,
                    "result_count": result_count,
                    "outcome": outcome,
                    "audit_event_id": audit_event_id,
                    "previous_event_hash": last["event_hash"] if last else None,
                }
                event["event_hash"] = event_hash(event)
                cur.execute(
                    """
                    INSERT INTO analysis_custody_events
                        (case_id, sequence_number, occurred_at, action_type, analyst_id, auth_mode, resource,
                         parameters_sha256, output_sha256, result_count, outcome, audit_event_id,
                         previous_event_hash, event_hash)
                    VALUES (%(case_id)s, %(sequence_number)s, %(occurred_at)s, %(action_type)s, %(analyst_id)s, %(auth_mode)s,
                            %(resource)s, %(parameters_sha256)s, %(output_sha256)s, %(result_count)s, %(outcome)s,
                            %(audit_event_id)s, %(previous_event_hash)s, %(event_hash)s)
                    """, event)
        return True
    except errors.UndefinedTable:
        logger.warning("custody chain table not available yet; event for case %s (%s) not chained", case_id, action_type)
        return False


_COLUMNS = ("custody_id, case_id, sequence_number, occurred_at, action_type, analyst_id, auth_mode, resource, "
            "parameters_sha256, output_sha256, result_count, outcome, audit_event_id, previous_event_hash, event_hash")


def verify(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Check a case's events (oldest first): consecutive numbers from 1, each previous hash equal to the one before, and every
    hash equal to the recomputed one. ``first_broken_sequence`` names the first event that fails."""
    previous: str | None = None
    for expected, event in enumerate(events, start=1):
        if (event["sequence_number"] != expected or event["previous_event_hash"] != previous
                or event_hash(event) != event["event_hash"]):
            return {"verified": False, "first_broken_sequence": expected, "events_checked": expected - 1}
        previous = event["event_hash"]
    return {"verified": True, "first_broken_sequence": None, "events_checked": len(events)}


def read_chain(store: psycopg.Connection, case_id: str) -> list[dict[str, Any]]:
    """The whole chain of a case, oldest first ([] when the table does not exist yet)."""
    try:
        with store.transaction():
            with store.cursor(row_factory=dict_row) as cur:
                cur.execute(f"SELECT {_COLUMNS} FROM analysis_custody_events WHERE case_id = %s ORDER BY sequence_number", (case_id,))
                return cur.fetchall()
    except errors.UndefinedTable:
        return []


def summary(events: list[dict[str, Any]]) -> dict[str, Any]:
    """Verification plus the numbers a report states: how many events, the first and last time, and the chain head hash."""
    result = verify(events)
    return {
        **result,
        "events": len(events),
        "first_event_at": events[0]["occurred_at"].isoformat() if events else None,
        "last_event_at": events[-1]["occurred_at"].isoformat() if events else None,
        "head_hash": events[-1]["event_hash"] if events else None,
    }
