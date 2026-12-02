"""DEV-ONLY shared audit / chain-of-custody store stubs (ports ``audit_store`` and
``custody_store``, adapter key ``dev_stub``).

A small SQLite file (setting ``D3_DEV_EVENT_STORE_FILE``) stands in for the two shared
stores, so it is a genuinely *separate* system from the D3 PostgreSQL database (no shared
transaction - exactly the situation the outbox exists for). Behaviour follows the PROPOSED
``EventDestination`` contract:

* idempotent by event_id (same payload hash -> original receipt, ``duplicate=True``);
* same event_id, different payload hash -> ``DestinationConflict``;
* payload hash verified on receipt -> mismatch is ``DestinationRejected``;
* an event of the wrong kind is rejected (audit store accepts only audit events, etc.);
* ``D3_DEV_EVENT_STORE_OFFLINE=audit,custody`` simulates an outage (``DestinationUnavailable``).

Receipt ids are labelled ``SAMPLE-D3-v1-RCPT-...``. Never used in production (the loader and
``app.cdr.core.location_safeguards`` refuse it, and ``dev_only`` is excluded from the production image).
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from datetime import UTC, datetime
from pathlib import Path

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import canonical_json, hashes_equal, sha256_hex
from app.cdr.integrations.ports import (
    DeliveryReceipt,
    DestinationConflict,
    DestinationRecord,
    DestinationRejected,
    DestinationUnavailable,
    EventEnvelope,
)

RECEIPT_PREFIX = "SAMPLE-D3-v1-RCPT-"
DESTINATIONS = ("audit", "custody")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS received_events (
    destination TEXT NOT NULL,
    event_id TEXT NOT NULL,
    payload_sha256 TEXT NOT NULL,
    envelope_json TEXT NOT NULL,
    receipt_id TEXT NOT NULL UNIQUE,
    received_at TEXT NOT NULL,
    delivery_count INTEGER NOT NULL DEFAULT 1,
    PRIMARY KEY (destination, event_id)
)
"""


class DevEventStore:
    supports_lookup = True

    def __init__(self, path: Path | str, destination: str, *, offline: bool = False) -> None:
        if destination not in DESTINATIONS:
            raise ValueError(f"unknown destination {destination!r}")
        self.name = destination
        self.path = Path(path)
        self.offline = offline

    # ------------------------------------------------------------------ helpers
    def _connect(self, timeout_seconds: float) -> sqlite3.Connection:
        if self.offline:
            raise DestinationUnavailable(f"DEV {self.name} store configured as offline")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self.path, timeout=timeout_seconds, isolation_level=None)
            conn.execute(_SCHEMA)
        except (OSError, sqlite3.Error) as exc:
            raise DestinationUnavailable(f"DEV {self.name} store not reachable") from exc
        return conn

    # ------------------------------------------------------------------ port
    def deliver(self, envelope: EventEnvelope, *, timeout_seconds: float) -> DeliveryReceipt:
        if envelope.event_kind != self.name:
            raise DestinationRejected(f"{self.name} store does not accept {envelope.event_kind}")
        if not hashes_equal(sha256_hex(canonical_json(envelope.payload)), envelope.payload_sha256):
            raise DestinationRejected("payload hash does not match payload")
        if envelope.payload.get("event_id") != str(envelope.event_id):
            raise DestinationRejected("payload event_id does not match envelope")
        conn = self._connect(timeout_seconds)
        try:
            conn.execute("BEGIN IMMEDIATE")
            row = conn.execute(
                "SELECT payload_sha256, receipt_id, received_at FROM received_events"
                " WHERE destination=? AND event_id=?",
                (self.name, str(envelope.event_id)),
            ).fetchone()
            if row is not None:
                if not hashes_equal(row[0], envelope.payload_sha256):
                    conn.execute("ROLLBACK")
                    raise DestinationConflict("event_id already stored with different content")
                conn.execute(
                    "UPDATE received_events SET delivery_count = delivery_count + 1"
                    " WHERE destination=? AND event_id=?",
                    (self.name, str(envelope.event_id)),
                )
                conn.execute("COMMIT")
                return DeliveryReceipt(
                    receipt_id=row[1],
                    event_id=envelope.event_id,
                    payload_sha256=row[0],
                    accepted_at=row[2],
                    duplicate=True,
                )
            receipt_id = RECEIPT_PREFIX + uuid.uuid4().hex
            accepted_at = datetime.now(UTC).isoformat()
            conn.execute(
                "INSERT INTO received_events (destination, event_id, payload_sha256,"
                " envelope_json, receipt_id, received_at) VALUES (?, ?, ?, ?, ?, ?)",
                (
                    self.name,
                    str(envelope.event_id),
                    envelope.payload_sha256,
                    json.dumps(_envelope_dict(envelope), sort_keys=True),
                    receipt_id,
                    accepted_at,
                ),
            )
            conn.execute("COMMIT")
            return DeliveryReceipt(
                receipt_id=receipt_id,
                event_id=envelope.event_id,
                payload_sha256=envelope.payload_sha256,
                accepted_at=accepted_at,
            )
        except sqlite3.OperationalError as exc:  # locked / busy
            raise DestinationUnavailable(f"DEV {self.name} store busy") from exc
        finally:
            conn.close()

    def lookup(self, event_id: uuid.UUID, *, timeout_seconds: float) -> DestinationRecord | None:
        conn = self._connect(timeout_seconds)
        try:
            row = conn.execute(
                "SELECT payload_sha256, receipt_id FROM received_events"
                " WHERE destination=? AND event_id=?",
                (self.name, str(event_id)),
            ).fetchone()
        except sqlite3.OperationalError as exc:
            raise DestinationUnavailable(f"DEV {self.name} store busy") from exc
        finally:
            conn.close()
        if row is None:
            return None
        return DestinationRecord(event_id=event_id, payload_sha256=row[0], receipt_id=row[1])

    # ------------------------------------------------------------------ test/dev helpers
    def stored(self, event_id: uuid.UUID) -> dict | None:
        """Full stored record (DEV inspection only)."""
        conn = self._connect(5.0)
        try:
            row = conn.execute(
                "SELECT envelope_json, receipt_id, delivery_count FROM received_events"
                " WHERE destination=? AND event_id=?",
                (self.name, str(event_id)),
            ).fetchone()
        finally:
            conn.close()
        if row is None:
            return None
        return {"envelope": json.loads(row[0]), "receipt_id": row[1], "delivery_count": row[2]}

    def remove(self, event_id: uuid.UUID) -> None:
        """Simulate a destination that lost a record (DEV/test only)."""
        conn = self._connect(5.0)
        try:
            conn.execute(
                "DELETE FROM received_events WHERE destination=? AND event_id=?",
                (self.name, str(event_id)),
            )
        finally:
            conn.close()


def _envelope_dict(envelope: EventEnvelope) -> dict:
    return {
        "schema": envelope.schema,
        "event_id": str(envelope.event_id),
        "event_kind": envelope.event_kind,
        "event_type": envelope.event_type,
        "aggregate_key": envelope.aggregate_key,
        "sequence_no": envelope.sequence_no,
        "occurred_at": envelope.occurred_at,
        "payload": envelope.payload,
        "payload_sha256": envelope.payload_sha256,
        "source_module": envelope.source_module,
        "source_ref": envelope.source_ref,
    }


def _build(settings: Settings, destination: str) -> DevEventStore:
    if settings.is_production:
        raise RuntimeError("DEV-ONLY event store refused in production")
    if not settings.dev_event_store_file:
        raise RuntimeError("D3_DEV_EVENT_STORE_FILE is not configured")
    offline = {
        part.strip() for part in (settings.dev_event_store_offline or "").split(",") if part.strip()
    }
    unknown = offline - set(DESTINATIONS)
    if unknown:
        raise RuntimeError(f"D3_DEV_EVENT_STORE_OFFLINE has unknown values: {sorted(unknown)}")
    return DevEventStore(settings.dev_event_store_file, destination, offline=destination in offline)


def build_audit_store(settings: Settings) -> DevEventStore:
    return _build(settings, "audit")


def build_custody_store(settings: Settings) -> DevEventStore:
    return _build(settings, "custody")
