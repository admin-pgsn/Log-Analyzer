"""``cdr_d3.d3_event_outbox`` - reliable delivery buffer for D3's own audit/custody events.

The outbox is NOT the audit record; the shared stores (PROPOSED contracts C-05/C-06) are.
Event content is immutable; only delivery-state columns may change (trigger + column grants).
Status transitions (guard trigger v3, migration 0003_phase0):
    pending     -> processing | retrying | delivered | dead_letter
    processing  -> processing (re-claim of an expired lease) | retrying | delivered | dead_letter
    retrying    -> processing | delivered | dead_letter
    dead_letter -> pending    (audited manual replay)
                 | delivered  (reconciliation: the destination confirms it holds the event)
    delivered   -> delivered  (only reconciled_at may be set, once)

``d3_outbox_delivery_log`` is the append-only history of every delivery outcome.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Identity,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.location_base import Base


class OutboxEventKind(StrEnum):
    AUDIT = "audit"
    CUSTODY = "custody"


class OutboxStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"  # Step 6: claimed by a dispatcher under a lease
    RETRYING = "retrying"
    DELIVERED = "delivered"
    DEAD_LETTER = "dead_letter"


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class EventOutbox(Base):
    __tablename__ = "d3_event_outbox"

    outbox_id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    event_kind: Mapped[str] = mapped_column(String(8))
    aggregate_key: Mapped[str] = mapped_column(String(128))
    sequence_no: Mapped[int] = mapped_column(BigInteger)
    payload: Mapped[dict] = mapped_column(JSONB)
    payload_sha256: Mapped[str] = mapped_column(CHAR(64))
    status: Mapped[str] = mapped_column(String(16), server_default=OutboxStatus.PENDING.value)
    attempts: Mapped[int] = mapped_column(Integer, server_default=text("0"))
    next_attempt_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    last_error: Mapped[str | None] = mapped_column(Text)
    receipt_id: Mapped[str | None] = mapped_column(String(128))
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    reconciled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Step 6 delivery state
    lease_owner: Mapped[str | None] = mapped_column(String(128))
    lease_token: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error_code: Mapped[str | None] = mapped_column(String(32))
    attempts_at_replay: Mapped[int] = mapped_column(Integer, server_default=text("0"))

    __table_args__ = (
        UniqueConstraint("event_id"),
        UniqueConstraint("aggregate_key", "sequence_no"),
        CheckConstraint(_in("event_kind", OutboxEventKind), name="event_kind_valid"),
        CheckConstraint(_in("status", OutboxStatus), name="status_valid"),
        CheckConstraint("payload_sha256 ~ '^[0-9a-f]{64}$'", name="payload_sha256_hex"),
        CheckConstraint("sequence_no >= 1", name="sequence_positive"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint(
            "status <> 'delivered' OR (delivered_at IS NOT NULL AND receipt_id IS NOT NULL)",
            name="delivered_has_receipt",
        ),
        CheckConstraint(
            "reconciled_at IS NULL OR status = 'delivered'", name="reconciled_only_delivered"
        ),
        Index(
            "ix_d3_event_outbox_due",
            "next_attempt_at",
            postgresql_where=text("status IN ('pending', 'retrying')"),
        ),
        Index("ix_d3_event_outbox_status_created_at", "status", "created_at"),
        CheckConstraint(
            "(status = 'processing' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL"
            " AND lease_expires_at IS NOT NULL) OR (status <> 'processing' AND lease_owner IS NULL"
            " AND lease_token IS NULL AND lease_expires_at IS NULL)",
            name="lease_consistent",
        ),
        CheckConstraint(
            "attempts_at_replay >= 0 AND attempts_at_replay <= attempts",
            name="replay_within_attempts",
        ),
        Index(
            "ix_d3_event_outbox_lease_expires_at",
            "lease_expires_at",
            postgresql_where=text("status = 'processing'"),
        ),
        Index("ix_d3_event_outbox_order", "aggregate_key", "event_kind", "sequence_no"),
    )


class DeliveryLogAction(StrEnum):
    DELIVERY = "delivery"
    LEASE_EXPIRED = "lease_expired"
    MANUAL_REPLAY = "manual_replay"
    RECONCILE_CONFIRM = "reconcile_confirm"
    REDELIVERY = "redelivery"
    INTEGRITY_CHECK = "integrity_check"


class OutboxDeliveryLog(Base):
    """Append-only delivery history (no UPDATE/DELETE/TRUNCATE; trigger + grants)."""

    __tablename__ = "d3_outbox_delivery_log"

    log_id: Mapped[int] = mapped_column(BigInteger, Identity(always=False), primary_key=True)
    outbox_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cdr_d3.d3_event_outbox.outbox_id")
    )
    event_id: Mapped[uuid.UUID] = mapped_column(Uuid)
    action: Mapped[str] = mapped_column(String(24))
    outcome: Mapped[str] = mapped_column(String(24))
    attempt_no: Mapped[int | None] = mapped_column(Integer)
    error_code: Mapped[str | None] = mapped_column(String(32))
    worker_id: Mapped[str | None] = mapped_column(String(128))
    actor: Mapped[str | None] = mapped_column(String(64))
    note: Mapped[str | None] = mapped_column(String(500))
    receipt_id: Mapped[str | None] = mapped_column(String(128))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        CheckConstraint(_in("action", DeliveryLogAction), name="action_valid"),
        CheckConstraint(
            "action <> 'manual_replay' OR (actor IS NOT NULL AND note IS NOT NULL)",
            name="replay_has_actor_and_note",
        ),
        Index("ix_d3_outbox_delivery_log_event_id", "event_id", "log_id"),
    )
