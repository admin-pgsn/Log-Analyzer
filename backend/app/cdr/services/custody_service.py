"""Chain-of-custody events with a tamper-evident hash chain.

Each event's `event_hash` is the SHA-256 of a canonical JSON payload containing the
event's content and the previous event's hash. Changing, removing or reordering any
event breaks verification of every later event. (The database separately makes
`custody_events` append-only; see the initial migration.)
"""

import uuid
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from app.cdr.models.custody_event import CustodyEvent
from app.cdr.models.enums import ActorType, CustodyEventType
from app.cdr.security.hashing import sha256_json

# Bump if the payload layout changes, so older chains stay verifiable.
HASH_PAYLOAD_VERSION = 1


def _normalize_time(value: datetime) -> str:
    if value.tzinfo is None:
        raise ValueError("Custody timestamps must be timezone-aware.")
    return value.astimezone(UTC).isoformat(timespec="microseconds")


def compute_event_hash(event: CustodyEvent) -> str:
    payload = {
        "v": HASH_PAYLOAD_VERSION,
        "source_file_id": str(event.source_file_id),
        "case_id": event.case_id,
        "import_id": str(event.import_id) if event.import_id else None,
        "sequence_number": event.sequence_number,
        "event_type": event.event_type,
        "occurred_at": _normalize_time(event.occurred_at),
        "actor_type": event.actor_type,
        "actor_id": event.actor_id,
        "sha256_observed": event.sha256_observed,
        "details": event.details,
        "previous_event_hash": event.previous_event_hash,
    }
    return sha256_json(payload)


class CustodyChain:
    """Builds consecutive custody events for one source file."""

    def __init__(
        self,
        *,
        source_file_id: uuid.UUID,
        case_id: str,
        import_id: uuid.UUID | None,
        actor_type: ActorType,
        actor_id: str | None,
        previous: CustodyEvent | None = None,
    ) -> None:
        self.source_file_id = source_file_id
        self.case_id = case_id
        self.import_id = import_id
        self.actor_type = actor_type
        self.actor_id = actor_id
        self._last = previous
        self.events: list[CustodyEvent] = []

    def append(
        self,
        event_type: CustodyEventType,
        *,
        occurred_at: datetime | None = None,
        sha256_observed: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> CustodyEvent:
        event = CustodyEvent(
            source_file_id=self.source_file_id,
            case_id=self.case_id,
            import_id=self.import_id,
            sequence_number=(self._last.sequence_number + 1) if self._last else 1,
            event_type=event_type.value,
            # Set by the application (not the DB default) so the hash covers it.
            occurred_at=occurred_at or datetime.now(UTC),
            actor_type=self.actor_type.value,
            actor_id=self.actor_id,
            sha256_observed=sha256_observed,
            details=details,
            previous_event_hash=self._last.event_hash if self._last else None,
        )
        event.event_hash = compute_event_hash(event)
        self.events.append(event)
        self._last = event
        return event


def verify_chain(events: Sequence[CustodyEvent]) -> bool:
    """True if events form an unbroken chain starting at sequence 1 with valid hashes."""
    previous_hash: str | None = None
    for expected_sequence, event in enumerate(
        sorted(events, key=lambda e: e.sequence_number), start=1
    ):
        if event.sequence_number != expected_sequence:
            return False
        if event.previous_event_hash != previous_hash:
            return False
        if compute_event_hash(event) != event.event_hash:
            return False
        previous_hash = event.event_hash
    return True
