"""Outbox dispatcher: reliable delivery to the shared audit (C-05) and custody (C-06) stores.

Workflow (one batch):

1. CLAIM (short transaction): due ``pending``/``retrying`` events, plus ``processing`` events
   whose lease expired (crashed worker), are locked with ``FOR UPDATE SKIP LOCKED`` and set to
   ``processing`` with a fresh lease token, ``attempts + 1`` and ``lease_expires_at``.
   Ordering: an event is eligible only when every earlier event (lower ``sequence_no``) of the
   same aggregate AND kind is delivered, so each (aggregate, kind) has at most one event in
   flight and destinations receive them in order.
2. VERIFY: the payload is re-hashed; a mismatch with ``payload_sha256`` (tampering) is never
   sent - the event is dead-lettered with ``payload_integrity``.
3. DELIVER (no transaction open): the destination is called with a caller-enforced timeout.
4. COMPLETE (short transaction, fenced): ``UPDATE ... WHERE status='processing' AND
   lease_token=<ours>``. If another worker re-claimed the event in the meantime the update
   matches nothing (``lease_lost``) and the other worker's result stands. Destinations are
   idempotent by ``event_id``, so a repeated delivery never creates a second record.

An event is marked ``delivered`` ONLY with a receipt whose event_id and payload hash match.
Every outcome is written to the append-only ``d3_outbox_delivery_log`` in the same
transaction as the status change. Logs and stored errors never contain payload contents.
"""

from __future__ import annotations

import logging
import re
import secrets
import threading
import uuid
from collections import Counter
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import canonical_json, hashes_equal, sha256_hex
from app.cdr.integrations.ports import (
    DeliveryReceipt,
    DestinationError,
    DestinationTimeout,
    EventDestination,
    EventEnvelope,
)
from app.cdr.models.event_outbox import DeliveryLogAction, EventOutbox, OutboxDeliveryLog

logger = logging.getLogger("d3.outbox")

_SAFE_TEXT = re.compile(r"[^A-Za-z0-9 _.,:;()/-]")
_RECEIPT_ID = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class ErrorCode(StrEnum):
    UNAVAILABLE = "unavailable"
    TIMEOUT = "timeout"
    REJECTED = "rejected"
    CONFLICT = "conflict"
    INVALID_RECEIPT = "invalid_receipt"
    NO_DESTINATION = "no_destination"
    PAYLOAD_INTEGRITY = "payload_integrity"
    LEASE_EXPIRED = "lease_expired"
    UNEXPECTED = "unexpected_error"


PERMANENT_CODES = frozenset({ErrorCode.REJECTED, ErrorCode.CONFLICT, ErrorCode.PAYLOAD_INTEGRITY})


class Outcome(StrEnum):
    DELIVERED = "delivered"
    DUPLICATE = "duplicate"  # delivered; destination already held the event
    RETRY_SCHEDULED = "retry_scheduled"
    DEAD_LETTERED = "dead_lettered"
    LEASE_LOST = "lease_lost"


class OutboxStateError(RuntimeError):
    """A manual action was requested for an event in the wrong state."""


def safe_text(value: str, limit: int = 200) -> str:
    """Restrict free text from adapters to a harmless character set and length."""
    return _SAFE_TEXT.sub("?", value)[:limit]


def classify_error(exc: BaseException) -> tuple[ErrorCode, str]:
    """Map an exception to (code, safe detail). Raw exception text is never stored."""
    if isinstance(exc, DestinationError):
        try:
            code = ErrorCode(exc.code)
        except ValueError:
            code = ErrorCode.UNEXPECTED
        return code, safe_text(exc.safe_detail or code.value)
    return ErrorCode.UNEXPECTED, f"unexpected error ({type(exc).__name__})"


def call_with_timeout[T](fn: Callable[..., T], timeout: float, *args: Any, **kwargs: Any) -> T:
    """Run ``fn`` in a separate thread; raise DestinationTimeout after ``timeout`` seconds.

    A timed-out call keeps running in its worker thread until it returns on its own; its
    result is ignored (the destination is idempotent, so a late success is harmless).
    Python cannot kill a thread, so a destination call that never returns also delays the
    process exit - production adapters must set their own network timeouts (contract C-05/06).
    """
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="d3-outbox-call")
    try:
        future = executor.submit(fn, *args, **kwargs)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout as exc:
            raise DestinationTimeout(f"no answer within {timeout:g} s") from exc
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


@dataclass(frozen=True)
class RetryPolicy:
    """Exponential backoff: delay(n) = min(max, base * 2**(n-1)), reduced by up to ``jitter``."""

    max_attempts: int = 12
    base_seconds: float = 5.0
    max_seconds: float = 900.0
    jitter: float = 0.2

    @classmethod
    def from_settings(cls, settings: Settings) -> RetryPolicy:
        return cls(
            max_attempts=settings.outbox_max_attempts,
            base_seconds=settings.outbox_retry_base_seconds,
            max_seconds=settings.outbox_retry_max_seconds,
            jitter=settings.outbox_retry_jitter,
        )

    def delay_seconds(self, attempt: int, rand: Callable[[], float]) -> float:
        raw = min(self.max_seconds, self.base_seconds * (2 ** max(0, attempt - 1)))
        return raw * (1.0 - self.jitter * rand())


@dataclass(frozen=True)
class Claim:
    outbox_id: int
    event_id: uuid.UUID
    event_kind: str
    aggregate_key: str
    sequence_no: int
    payload: dict = field(repr=False)
    payload_sha256: str = ""
    lease_token: uuid.UUID | None = None
    attempt_no: int = 0  # total attempts including this one
    attempts_since_replay: int = 0
    reclaimed: bool = False  # the previous worker's lease had expired

    def envelope(self) -> EventEnvelope:
        return EventEnvelope(
            event_id=self.event_id,
            event_kind=self.event_kind,
            event_type=str(self.payload.get("event_type", "")),
            aggregate_key=self.aggregate_key,
            sequence_no=self.sequence_no,
            occurred_at=str(self.payload.get("occurred_at", "")),
            payload=self.payload,
            payload_sha256=self.payload_sha256,
            source_ref=f"cdr_d3.d3_event_outbox/{self.outbox_id}",
        )


@dataclass
class DispatchStats:
    claimed: int = 0
    outcomes: Counter = field(default_factory=Counter)

    def merge(self, other: DispatchStats) -> None:
        self.claimed += other.claimed
        self.outcomes.update(other.outcomes)

    def as_dict(self) -> dict[str, int]:
        return {"claimed": self.claimed, **{k.value: v for k, v in self.outcomes.items()}}


def escape_like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


_CANDIDATES_SQL = """
SELECT o.outbox_id, o.status, o.attempts, o.attempts_at_replay
FROM cdr_d3.d3_event_outbox o
WHERE ((o.status IN ('pending', 'retrying') AND o.next_attempt_at <= now())
       OR (o.status = 'processing' AND o.lease_expires_at < now()))
  AND (CAST(:prefix AS text) IS NULL OR o.aggregate_key LIKE CAST(:prefix AS text) ESCAPE '\\')
  AND NOT EXISTS (
      SELECT 1 FROM cdr_d3.d3_event_outbox p
      WHERE p.aggregate_key = o.aggregate_key AND p.event_kind = o.event_kind
        AND p.sequence_no < o.sequence_no AND p.status <> 'delivered')
ORDER BY o.next_attempt_at, o.outbox_id
LIMIT :limit
FOR UPDATE OF o SKIP LOCKED
"""

_CLAIM_SQL = """
UPDATE cdr_d3.d3_event_outbox
SET status = 'processing', lease_owner = :worker, lease_token = :token,
    lease_expires_at = now() + make_interval(secs => :lease),
    attempts = attempts + 1, last_attempt_at = now()
WHERE outbox_id = ANY(:ids)
RETURNING outbox_id, event_id, event_kind, aggregate_key, sequence_no, payload,
          payload_sha256, attempts, attempts_at_replay
"""

# Completion statements are fenced: they only match while we still hold the lease.
_DELIVERED_SQL = (
    "UPDATE cdr_d3.d3_event_outbox SET status = 'delivered', receipt_id = :rid,"
    " delivered_at = now(), lease_owner = NULL, lease_token = NULL, lease_expires_at = NULL"
    " WHERE outbox_id = :id AND status = 'processing' AND lease_token = :token"
)
_DEAD_LETTER_SQL = (
    "UPDATE cdr_d3.d3_event_outbox SET status = 'dead_letter', lease_owner = NULL,"
    " lease_token = NULL, lease_expires_at = NULL, last_error = :detail, last_error_code = :code"
    " WHERE outbox_id = :id AND status = 'processing' AND lease_token = :token"
)
_RETRY_SQL = (
    "UPDATE cdr_d3.d3_event_outbox SET status = 'retrying', lease_owner = NULL,"
    " lease_token = NULL, lease_expires_at = NULL, last_error = :detail, last_error_code = :code,"
    " next_attempt_at = now() + make_interval(secs => :delay)"
    " WHERE outbox_id = :id AND status = 'processing' AND lease_token = :token"
)
_EXPIRED_DEAD_LETTER_SQL = (
    "UPDATE cdr_d3.d3_event_outbox SET status = 'dead_letter', lease_owner = NULL,"
    " lease_token = NULL, lease_expires_at = NULL, last_error_code = :code, last_error = :detail"
    " WHERE outbox_id = :id AND status = 'processing' RETURNING event_id, attempts"
)
_REPLAY_SQL = (
    "UPDATE cdr_d3.d3_event_outbox SET status = 'pending', attempts_at_replay = attempts,"
    " next_attempt_at = now() WHERE outbox_id = :id AND status = 'dead_letter'"
)


def add_log(
    session: Session,
    *,
    outbox_id: int,
    event_id: uuid.UUID,
    action: DeliveryLogAction,
    outcome: str,
    attempt_no: int | None = None,
    error_code: str | None = None,
    worker_id: str | None = None,
    actor: str | None = None,
    note: str | None = None,
    receipt_id: str | None = None,
) -> None:
    session.add(
        OutboxDeliveryLog(
            outbox_id=outbox_id,
            event_id=event_id,
            action=action.value,
            outcome=outcome,
            attempt_no=attempt_no,
            error_code=error_code,
            worker_id=worker_id,
            actor=actor,
            note=note,
            receipt_id=receipt_id,
        )
    )


def receipt_problem(receipt: object, event_id: uuid.UUID, payload_sha256: str) -> str | None:
    """None when the receipt is a valid confirmation for exactly this event and payload."""
    if not isinstance(receipt, DeliveryReceipt):
        return "destination returned no receipt"
    if receipt.event_id != event_id:
        return "receipt is for a different event"
    if not isinstance(receipt.payload_sha256, str) or not hashes_equal(
        receipt.payload_sha256, payload_sha256
    ):
        return "receipt payload hash does not match"
    if not isinstance(receipt.receipt_id, str) or not _RECEIPT_ID.match(receipt.receipt_id):
        return "receipt id missing or malformed"
    return None


def payload_intact(event_id: uuid.UUID, payload: dict, payload_sha256: str) -> bool:
    return hashes_equal(sha256_hex(canonical_json(payload)), payload_sha256) and payload.get(
        "event_id"
    ) == str(event_id)


class OutboxDispatcher:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        destinations: Mapping[str, EventDestination],
        *,
        policy: RetryPolicy | None = None,
        worker_id: str | None = None,
        batch_size: int = 50,
        lease_seconds: int = 120,
        timeout_seconds: float = 30.0,
        aggregate_prefix: str | None = None,
        rand: Callable[[], float] | None = None,
    ) -> None:
        if lease_seconds <= timeout_seconds:
            raise ValueError("lease_seconds must be greater than timeout_seconds")
        self._sessions = sessions
        self._destinations = dict(destinations)
        self.policy = policy or RetryPolicy()
        self.worker_id = worker_id or f"d3-outbox-{uuid.uuid4().hex[:12]}"
        self._batch_size = batch_size
        self._lease_seconds = lease_seconds
        self._timeout = timeout_seconds
        self._prefix = escape_like(aggregate_prefix) if aggregate_prefix else None
        self._rand = rand or secrets.SystemRandom().random

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        sessions: sessionmaker[Session],
        destinations: Mapping[str, EventDestination],
        **kwargs: Any,
    ) -> OutboxDispatcher:
        return cls(
            sessions,
            destinations,
            policy=RetryPolicy.from_settings(settings),
            batch_size=settings.outbox_batch_size,
            lease_seconds=settings.outbox_lease_seconds,
            timeout_seconds=settings.outbox_delivery_timeout_seconds,
            **kwargs,
        )

    # ------------------------------------------------------------------ claim
    def claim_batch(self, limit: int | None = None) -> list[Claim]:
        token = uuid.uuid4()
        with self._sessions.begin() as session:
            candidates = session.execute(
                text(_CANDIDATES_SQL),
                {"prefix": self._prefix, "limit": limit or self._batch_size},
            ).all()
            if not candidates:
                return []
            reclaimed = {c.outbox_id for c in candidates if c.status == "processing"}
            exhausted = {
                c.outbox_id
                for c in candidates
                if c.outbox_id in reclaimed
                and c.attempts - c.attempts_at_replay >= self.policy.max_attempts
            }
            for outbox_id in sorted(exhausted):
                self._dead_letter_expired(session, outbox_id)
            ids = [c.outbox_id for c in candidates if c.outbox_id not in exhausted]
            if not ids:
                return []
            rows = session.execute(
                text(_CLAIM_SQL),
                {
                    "worker": self.worker_id,
                    "token": token,
                    "lease": self._lease_seconds,
                    "ids": ids,
                },
            ).all()
            claims = []
            for r in rows:
                if r.outbox_id in reclaimed:
                    add_log(
                        session,
                        outbox_id=r.outbox_id,
                        event_id=r.event_id,
                        action=DeliveryLogAction.LEASE_EXPIRED,
                        outcome="reclaimed",
                        attempt_no=r.attempts - 1,
                        error_code=ErrorCode.LEASE_EXPIRED.value,
                        worker_id=self.worker_id,
                    )
                claims.append(
                    Claim(
                        outbox_id=r.outbox_id,
                        event_id=r.event_id,
                        event_kind=r.event_kind,
                        aggregate_key=r.aggregate_key,
                        sequence_no=r.sequence_no,
                        payload=r.payload,
                        payload_sha256=r.payload_sha256,
                        lease_token=token,
                        attempt_no=r.attempts,
                        attempts_since_replay=r.attempts - r.attempts_at_replay,
                        reclaimed=r.outbox_id in reclaimed,
                    )
                )
        claims.sort(key=lambda c: (c.aggregate_key, c.event_kind, c.sequence_no))
        return claims

    def _dead_letter_expired(self, session: Session, outbox_id: int) -> None:
        row = session.execute(
            text(_EXPIRED_DEAD_LETTER_SQL),
            {
                "id": outbox_id,
                "code": ErrorCode.LEASE_EXPIRED.value,
                "detail": "worker did not complete; attempt limit reached",
            },
        ).one()
        add_log(
            session,
            outbox_id=outbox_id,
            event_id=row.event_id,
            action=DeliveryLogAction.LEASE_EXPIRED,
            outcome=Outcome.DEAD_LETTERED.value,
            attempt_no=row.attempts,
            error_code=ErrorCode.LEASE_EXPIRED.value,
            worker_id=self.worker_id,
        )
        logger.error(
            "outbox event dead-lettered after repeated worker failure",
            extra={"event_id": str(row.event_id)},
        )

    # ------------------------------------------------------------------ process
    def process(self, claim: Claim) -> Outcome:
        if not payload_intact(claim.event_id, claim.payload, claim.payload_sha256):
            logger.critical(
                "outbox payload integrity failure; event NOT sent",
                extra={"event_id": str(claim.event_id)},
            )
            return self._fail(
                claim,
                ErrorCode.PAYLOAD_INTEGRITY,
                "stored payload does not match payload_sha256",
                action=DeliveryLogAction.INTEGRITY_CHECK,
            )
        destination = self._destinations.get(claim.event_kind)
        if destination is None:
            return self._fail(claim, ErrorCode.NO_DESTINATION, "no destination configured")
        try:
            receipt = call_with_timeout(
                destination.deliver, self._timeout, claim.envelope(), timeout_seconds=self._timeout
            )
        except Exception as exc:  # noqa: BLE001 - every failure is classified, never lost
            code, detail = classify_error(exc)
            return self._fail(claim, code, detail)
        problem = receipt_problem(receipt, claim.event_id, claim.payload_sha256)
        if problem:
            return self._fail(claim, ErrorCode.INVALID_RECEIPT, problem)
        return self._complete(claim, receipt)

    def _complete(self, claim: Claim, receipt: DeliveryReceipt) -> Outcome:
        outcome = Outcome.DUPLICATE if receipt.duplicate else Outcome.DELIVERED
        with self._sessions.begin() as session:
            done = session.execute(
                text(_DELIVERED_SQL),
                {"id": claim.outbox_id, "token": claim.lease_token, "rid": receipt.receipt_id},
            ).rowcount
            add_log(
                session,
                outbox_id=claim.outbox_id,
                event_id=claim.event_id,
                action=DeliveryLogAction.DELIVERY,
                outcome=outcome.value if done else Outcome.LEASE_LOST.value,
                attempt_no=claim.attempt_no,
                worker_id=self.worker_id,
                receipt_id=receipt.receipt_id,
            )
        if not done:
            logger.warning("outbox lease lost", extra={"event_id": str(claim.event_id)})
            return Outcome.LEASE_LOST
        logger.info(
            "outbox event delivered",
            extra={"event_id": str(claim.event_id), "outcome": outcome.value},
        )
        return outcome

    def _fail(
        self,
        claim: Claim,
        code: ErrorCode,
        detail: str,
        *,
        action: DeliveryLogAction = DeliveryLogAction.DELIVERY,
    ) -> Outcome:
        dead = code in PERMANENT_CODES or claim.attempts_since_replay >= self.policy.max_attempts
        if dead:
            sql = _DEAD_LETTER_SQL
            params: dict[str, Any] = {}
            outcome = Outcome.DEAD_LETTERED
        else:
            sql = _RETRY_SQL
            params = {"delay": self.policy.delay_seconds(claim.attempts_since_replay, self._rand)}
            outcome = Outcome.RETRY_SCHEDULED
        with self._sessions.begin() as session:
            done = session.execute(
                text(sql),
                {
                    "id": claim.outbox_id,
                    "token": claim.lease_token,
                    "detail": safe_text(detail),
                    "code": code.value,
                    **params,
                },
            ).rowcount
            add_log(
                session,
                outbox_id=claim.outbox_id,
                event_id=claim.event_id,
                action=action,
                outcome=outcome.value if done else Outcome.LEASE_LOST.value,
                attempt_no=claim.attempt_no,
                error_code=code.value,
                worker_id=self.worker_id,
            )
        if not done:
            return Outcome.LEASE_LOST
        log = logger.error if dead else logger.warning
        log(
            "outbox delivery failed",
            extra={
                "event_id": str(claim.event_id),
                "error_code": code.value,
                "attempt": claim.attempt_no,
                "outcome": outcome.value,
            },
        )
        return outcome

    # ------------------------------------------------------------------ loops
    def run_once(self) -> DispatchStats:
        """Claim one batch and process every claimed event."""
        stats = DispatchStats()
        claims = self.claim_batch()
        stats.claimed = len(claims)
        for claim in claims:
            stats.outcomes[self.process(claim)] += 1
        return stats

    def drain(self, max_batches: int = 1000) -> DispatchStats:
        """Run batches until nothing is due (or ``max_batches`` is reached)."""
        total = DispatchStats()
        for _ in range(max_batches):
            stats = self.run_once()
            total.merge(stats)
            if stats.claimed == 0:
                break
        return total

    def run_forever(self, stop: threading.Event, poll_seconds: float = 5.0) -> DispatchStats:
        total = DispatchStats()
        while not stop.is_set():
            stats = self.run_once()
            total.merge(stats)
            if stats.claimed == 0:
                stop.wait(poll_seconds)
        return total


def load_destinations(settings: Settings) -> dict[str, EventDestination]:
    from app.cdr.integrations.loader import load_adapter

    return {
        "audit": load_adapter("audit_store", settings),
        "custody": load_adapter("custody_store", settings),
    }


# ---------------------------------------------------------------------- manual recovery
_LONG_DIGITS = re.compile(r"\d{7,}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
# Bounds of a manual note / export justification (after stripping surrounding whitespace).
NOTE_MIN_CHARS = 1
NOTE_MAX_CHARS = 500


def validate_note(note: str) -> str:
    note = (note or "").strip()
    if not NOTE_MIN_CHARS <= len(note) <= NOTE_MAX_CHARS:
        raise ValueError("note must be 1-500 characters")
    if _CONTROL.search(note):
        raise ValueError("note must not contain control characters")
    if _LONG_DIGITS.search(note):
        raise ValueError("note must not contain identifiers (7 or more consecutive digits)")
    return note


def replay_dead_letter(
    sessions: sessionmaker[Session], event_id: uuid.UUID, *, actor: str, note: str
) -> None:
    """Manually return a dead-lettered event to ``pending`` (audited).

    The event content is untouched; ``attempts`` is preserved and ``attempts_at_replay`` is
    set to it, so the event receives a fresh retry budget. The replay is recorded in the
    delivery log (actor + note) and as an ``outbox.event_replayed`` audit event.
    """
    from app.cdr.outbox.writer import EventType, append_event

    note = validate_note(note)
    if not actor or len(actor) > 64:
        raise ValueError("actor must be 1-64 characters")
    with sessions.begin() as session:
        row = session.execute(
            select(EventOutbox).where(EventOutbox.event_id == event_id).with_for_update()
        ).scalar_one_or_none()
        if row is None:
            raise OutboxStateError("event not found")
        if row.status != "dead_letter":
            raise OutboxStateError(f"only dead_letter events can be replayed (status {row.status})")
        session.execute(
            text(_REPLAY_SQL),
            {"id": row.outbox_id},
        )
        add_log(
            session,
            outbox_id=row.outbox_id,
            event_id=row.event_id,
            action=DeliveryLogAction.MANUAL_REPLAY,
            outcome="replayed",
            attempt_no=row.attempts,
            error_code=row.last_error_code,
            actor=actor,
            note=note,
        )
        append_event(
            session,
            event_type=EventType.OUTBOX_EVENT_REPLAYED,
            aggregate_key=f"outbox:{row.event_id}",
            actor=actor,
            target_type="outbox_event",
            target_id=str(row.event_id),
            details={
                "event_kind": row.event_kind,
                "attempts": row.attempts,
                "last_error_code": row.last_error_code,
            },
        )
    logger.warning("outbox event manually replayed", extra={"event_id": str(event_id)})
