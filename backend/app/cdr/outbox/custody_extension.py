"""Phase 1 custody writer (owner decision 2026-11-08: P1-B9 Option A).

The frozen Phase 0 writer (``app.cdr.outbox.writer``) classifies an event as custody only when its
type is in its own ``CUSTODY_EVENTS``; it is NOT changed. This separate writer appends the
owner-approved Phase 1 custody events with ``event_kind = 'custody'`` and otherwise exactly the
same rules as the frozen writer:

* the same payload schema (``d3.event.v0``) and keys;
* the same transaction-scoped advisory lock on the aggregate key and the same per-aggregate
  ``sequence_no`` rule (shared with the frozen writer for the same aggregate);
* the same ``payload_sha256`` (``sha256_hex(canonical_json(payload))``);
* written in the caller's transaction (an action never commits without its event).

Only the allow-listed types are accepted; Phase 0 event types (which must keep using the frozen
writer) and any other type are refused. ``event_kind`` stays immutable (Phase 0 database guard)
and delivery routes custody rows to the custody store (C-06). C-06 acceptance of these event
types by the custody-store owner is an EXTERNAL dependency: production custody integration is
not claimed until it is confirmed and the real store is connected.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cdr.domain.hashing import canonical_json, sha256_hex
from app.cdr.models.event_outbox import EventOutbox, OutboxEventKind
from app.cdr.outbox.writer import EVENT_SCHEMA, EventType

# Owner-approved Phase 1 custody events (2026-11-08). Changing this set needs an owner decision.
PHASE1_CUSTODY_EVENTS = frozenset({"evidence.verified", "report.created", "tower.import.completed"})

_PHASE0_TYPES = frozenset(t.value for t in EventType)


class CustodyEventRefused(ValueError):
    """The event type may not be written by the Phase 1 custody writer."""


def is_phase1_custody(event_type: str) -> bool:
    return str(event_type) in PHASE1_CUSTODY_EVENTS


def append_custody_event(
    session: Session,
    *,
    event_type: str,
    aggregate_key: str,
    actor: str,
    target_type: str,
    target_id: str,
    case_id: str | None = None,
    details: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> uuid.UUID:
    """Append one Phase 1 custody event to the outbox inside the caller's transaction."""
    name = str(event_type)
    if name in _PHASE0_TYPES:
        raise CustodyEventRefused("phase0_event_type_uses_the_frozen_writer")
    if name not in PHASE1_CUSTODY_EVENTS:
        raise CustodyEventRefused("event_type_not_custody_approved")
    occurred = occurred_at or datetime.now(UTC)
    event_id = uuid.uuid4()
    payload = {
        "schema": EVENT_SCHEMA,
        "event_id": str(event_id),
        "event_type": name,
        "source_module": "D3",
        "occurred_at": occurred.isoformat(),
        "actor": actor,
        "case_id": case_id,
        "target": {"type": target_type, "id": target_id},
        "details": details or {},
    }
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(aggregate_key, 0))))
    next_sequence = session.scalar(
        select(func.coalesce(func.max(EventOutbox.sequence_no), 0) + 1).where(
            EventOutbox.aggregate_key == aggregate_key
        )
    )
    session.add(
        EventOutbox(
            event_id=event_id,
            event_kind=OutboxEventKind.CUSTODY.value,
            aggregate_key=aggregate_key,
            sequence_no=next_sequence,
            payload=payload,
            payload_sha256=sha256_hex(canonical_json(payload)),
            occurred_at=occurred,
        )
    )
    session.flush()
    return event_id
