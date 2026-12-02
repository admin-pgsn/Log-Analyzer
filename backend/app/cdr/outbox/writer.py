"""Transactional outbox writer.

Events are written in the SAME database transaction as the action they describe, so an
action can never commit without its event (plan v2.1, section 5). Delivery to the shared
audit/custody stores (PROPOSED contracts C-05/C-06) is done by ``app.cdr.outbox.delivery``
(Phase 0 Step 6).

Payload schema ``d3.event.v0`` is PROPOSED (to be agreed with Developers 1 and 2):

    {
      "schema": "d3.event.v0",
      "event_type": "file.finalized",
      "source_module": "D3",
      "occurred_at": "2026-11-07T05:00:00+00:00",
      "actor": "SAMPLE-D3-v1-user-analyst-01",
      "case_id": null,
      "target": {"type": "file", "id": "<uuid>"},
      "details": {...}            # never identifiers, file names or file contents
    }

Ordering: events with the same ``aggregate_key`` get consecutive ``sequence_no`` values,
assigned under a transaction-scoped advisory lock on that key.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cdr.domain.hashing import canonical_json, sha256_hex
from app.cdr.models.event_outbox import EventOutbox, OutboxEventKind

EVENT_SCHEMA = "d3.event.v0"


class EventType(StrEnum):
    # Custody-relevant (evidence handling)
    FILE_STAGED = "file.staged"
    FILE_FINALIZED = "file.finalized"
    FILE_INTEGRITY_FAILURE = "file.integrity_failure"
    FILE_MISSING = "file.missing"
    FILE_QUARANTINED = "file.quarantined"  # Step 5
    FILE_RELEASE_APPROVED = "file.release_approved"  # Step 5
    FILE_RELEASED = "file.released"  # Step 5
    FILE_REJECTED = "file.rejected"  # Step 5 (content, malware or manual)
    # Audit-relevant (operations)
    FILE_FAILED = "file.failed"
    FILE_ORPHAN_QUARANTINED = "file.orphan_moved"
    FILE_VALIDATED = "file.validated"  # Step 5 (passed or failed)
    FILE_SCANNED = "file.scanned"  # Step 5 (any verdict)
    UPLOAD_PRECHECK_REJECTED = "upload.rejected_precheck"  # Step 5 (nothing stored)
    STORAGE_RECONCILIATION = "storage.reconciliation_completed"
    OUTBOX_EVENT_REPLAYED = "outbox.event_replayed"  # Step 6 (manual recovery)
    OUTBOX_RECONCILIATION = "outbox.reconciliation_completed"  # Step 6
    # Step 7 (security): custody-relevant releases of stored evidence
    EVIDENCE_ACCESSED = "evidence.accessed"
    REPORT_EXPORTED = "report.exported"
    # Step 7 (security): audit-relevant security outcomes
    SECURITY_AUTHENTICATION_FAILED = "security.authentication_failed"
    SECURITY_ACCESS_DENIED = "security.access_denied"
    SECURITY_CASE_ACCESS_DENIED = "security.case_access_denied"
    SECURITY_PORT_UNAVAILABLE = "security.port_unavailable"
    IDENTIFIER_UNMASKED = "identifier.unmasked"


CUSTODY_EVENTS = frozenset(
    {
        EventType.FILE_STAGED,
        EventType.FILE_FINALIZED,
        EventType.FILE_INTEGRITY_FAILURE,
        EventType.FILE_MISSING,
        EventType.FILE_QUARANTINED,
        EventType.FILE_RELEASE_APPROVED,
        EventType.FILE_RELEASED,
        EventType.FILE_REJECTED,
        EventType.EVIDENCE_ACCESSED,  # Step 7
        EventType.REPORT_EXPORTED,  # Step 7
    }
)


def append_event(
    session: Session,
    *,
    event_type: EventType,
    aggregate_key: str,
    actor: str,
    target_type: str,
    target_id: str,
    case_id: str | None = None,
    details: dict[str, Any] | None = None,
    occurred_at: datetime | None = None,
) -> uuid.UUID:
    """Append one event to the outbox inside the caller's transaction."""
    occurred = occurred_at or datetime.now(UTC)
    event_id = uuid.uuid4()
    payload = {
        "schema": EVENT_SCHEMA,
        "event_id": str(event_id),
        "event_type": event_type.value,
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
            event_kind=(
                OutboxEventKind.CUSTODY if event_type in CUSTODY_EVENTS else OutboxEventKind.AUDIT
            ).value,
            aggregate_key=aggregate_key,
            sequence_no=next_sequence,
            payload=payload,
            payload_sha256=sha256_hex(canonical_json(payload)),
            occurred_at=occurred,
        )
    )
    session.flush()
    return event_id
