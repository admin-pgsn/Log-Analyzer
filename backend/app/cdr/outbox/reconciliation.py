"""Outbox reconciliation: find and safely resolve events that were not (provably) delivered.

Rules:
* never delete or modify event content (the trigger also forbids it);
* only delivery-state columns change, and every change is written to the delivery log;
* dead letters are NEVER replayed automatically (manual, audited ``replay``);
* an event is marked delivered only when the destination confirms it holds the event with
  the same payload hash;
* only one outbox reconciliation runs at a time (PostgreSQL advisory lock).

Finding codes (situation -> action):

* STUCK_PROCESSING_RELEASED  - lease expired (worker crashed) -> back to retrying, due now
* STUCK_PROCESSING_DEAD_LETTERED - lease expired and attempt limit reached -> dead_letter
* CONFIRMED_AT_DESTINATION - undelivered/dead-lettered event found at the destination with
  the same payload hash -> marked delivered with the destination's receipt
* UNDELIVERED - pending/retrying older than the threshold, not at the destination
  -> reported; a retrying event with retry budget left is made due now
* DEAD_LETTER - dead-lettered event, not at the destination -> manual replay required
* BLOCKED_BY_DEAD_LETTER - waiting behind an earlier undelivered dead letter of the same
  aggregate and kind (ordering) -> reported
* DESTINATION_CONFLICT - destination holds the event_id with a different payload hash
* LOOKUP_FAILED - destination could not be asked (unavailable/timeout) -> reported
* MISSING_AT_DESTINATION - (verify mode) delivered event no longer at the destination
  -> reported; with ``redeliver_missing`` it is re-sent idempotently and the new receipt logged
* RECEIPT_MISMATCH - (verify mode) destination holds the event under a different receipt
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.domain.hashing import hashes_equal
from app.cdr.integrations.ports import EventDestination
from app.cdr.models.event_outbox import DeliveryLogAction, EventOutbox, OutboxDeliveryLog
from app.cdr.outbox.delivery import (
    Claim,
    ErrorCode,
    add_log,
    call_with_timeout,
    classify_error,
    escape_like,
    receipt_problem,
)
from app.cdr.outbox.writer import EventType, append_event

RECONCILIATION_ACTOR = "system:d3-outbox-reconciliation"
ADVISORY_LOCK_KEY = 0x4433_4F42  # "D3OB"


class OutboxReconciliationAlreadyRunning(RuntimeError):
    pass


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class FindingCode(StrEnum):
    STUCK_PROCESSING_RELEASED = "STUCK_PROCESSING_RELEASED"
    STUCK_PROCESSING_DEAD_LETTERED = "STUCK_PROCESSING_DEAD_LETTERED"
    CONFIRMED_AT_DESTINATION = "CONFIRMED_AT_DESTINATION"
    UNDELIVERED = "UNDELIVERED"
    DEAD_LETTER = "DEAD_LETTER"
    BLOCKED_BY_DEAD_LETTER = "BLOCKED_BY_DEAD_LETTER"
    DESTINATION_CONFLICT = "DESTINATION_CONFLICT"
    LOOKUP_FAILED = "LOOKUP_FAILED"
    MISSING_AT_DESTINATION = "MISSING_AT_DESTINATION"
    RECEIPT_MISMATCH = "RECEIPT_MISMATCH"


@dataclass(frozen=True)
class Finding:
    code: FindingCode
    severity: Severity
    event_id: uuid.UUID
    event_kind: str
    detail: str


@dataclass
class OutboxReconciliationReport:
    started_at: datetime
    finished_at: datetime | None = None
    verify_delivered: bool = False
    findings: list[Finding] = field(default_factory=list)
    verified: int = 0  # delivered events confirmed at the destination (verify mode)
    handled: set[int] = field(default_factory=set, repr=False)  # outbox_ids acted on this run

    def add(self, code: FindingCode, severity: Severity, row, detail: str) -> None:
        self.findings.append(Finding(code, severity, row.event_id, row.event_kind, detail))
        if code is not FindingCode.BLOCKED_BY_DEAD_LETTER:
            self.handled.add(row.outbox_id)

    def counts(self) -> dict[str, int]:
        return dict(Counter(f.code.value for f in self.findings))

    def for_event(self, event_id: uuid.UUID) -> list[Finding]:
        return [f for f in self.findings if f.event_id == event_id]

    @property
    def critical(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is Severity.CRITICAL]


_ROW_COLUMNS = (
    "outbox_id, event_id, event_kind, aggregate_key, sequence_no, payload, payload_sha256,"
    " status, attempts, attempts_at_replay, receipt_id, next_attempt_at, last_error_code"
)


class OutboxReconciler:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        destinations: Mapping[str, EventDestination],
        *,
        max_attempts: int = 12,
        timeout_seconds: float = 30.0,
        aggregate_prefix: str | None = None,
        limit: int = 1000,
    ) -> None:
        self._sessions = sessions
        self._destinations = dict(destinations)
        self._max_attempts = max_attempts
        self._timeout = timeout_seconds
        self._prefix = escape_like(aggregate_prefix) if aggregate_prefix else None
        self._limit = limit

    def run(
        self,
        *,
        stale_after: timedelta,
        verify_delivered: bool = False,
        redeliver_missing: bool = False,
    ) -> OutboxReconciliationReport:
        report = OutboxReconciliationReport(
            started_at=datetime.now(UTC), verify_delivered=verify_delivered
        )
        with self._sessions() as lock_session:
            if not lock_session.scalar(select(func.pg_try_advisory_lock(ADVISORY_LOCK_KEY))):
                raise OutboxReconciliationAlreadyRunning("another outbox reconciliation is running")
            try:
                self._release_stuck(report)
                self._check_undelivered(report, stale_after)
                self._check_dead_letters(report)
                self._check_blocked(report)
                if verify_delivered:
                    self._verify_delivered(report, redeliver_missing)
                report.finished_at = datetime.now(UTC)
                with self._sessions.begin() as session:
                    append_event(
                        session,
                        event_type=EventType.OUTBOX_RECONCILIATION,
                        aggregate_key="outbox:reconciliation",
                        actor=RECONCILIATION_ACTOR,
                        target_type="outbox",
                        target_id="d3-event-outbox",
                        details={
                            "verify_delivered": verify_delivered,
                            "verified": report.verified,
                            "counts": report.counts(),
                        },
                    )
            finally:
                lock_session.scalar(select(func.pg_advisory_unlock(ADVISORY_LOCK_KEY)))
        return report

    # ------------------------------------------------------------------ helpers
    def _scope(self) -> str:
        return (
            "(CAST(:prefix AS text) IS NULL"
            " OR aggregate_key LIKE CAST(:prefix AS text) ESCAPE '\\')"
        )

    def _ids(self, where: str, **params) -> list[int]:
        with self._sessions() as session:
            return list(
                session.scalars(
                    text(
                        f"SELECT outbox_id FROM cdr_d3.d3_event_outbox WHERE {where}"  # noqa: S608
                        f" AND {self._scope()} ORDER BY outbox_id LIMIT :limit"
                    ),
                    {"prefix": self._prefix, "limit": self._limit, **params},
                )
            )

    def _lock(self, session: Session, outbox_id: int, statuses: tuple[str, ...]):
        """Lock one row (skip if a dispatcher holds it); None when it changed meanwhile."""
        row = session.execute(
            text(
                f"SELECT {_ROW_COLUMNS} FROM cdr_d3.d3_event_outbox"  # noqa: S608
                " WHERE outbox_id = :id FOR UPDATE SKIP LOCKED"
            ),
            {"id": outbox_id},
        ).one_or_none()
        if row is None or row.status not in statuses:
            return None
        return row

    def _lookup(self, report: OutboxReconciliationReport, row):
        """(supported, record) - record None when absent. Raises nothing."""
        destination = self._destinations.get(row.event_kind)
        if destination is None or not getattr(destination, "supports_lookup", False):
            return False, None
        try:
            record = call_with_timeout(
                destination.lookup, self._timeout, row.event_id, timeout_seconds=self._timeout
            )
        except Exception as exc:  # noqa: BLE001 - reported, never fatal
            code, detail = classify_error(exc)
            report.add(FindingCode.LOOKUP_FAILED, Severity.WARNING, row, f"{code.value}: {detail}")
            return None, None
        return True, record

    def _confirm(self, session: Session, report: OutboxReconciliationReport, row, record) -> None:
        session.execute(
            text(
                "UPDATE cdr_d3.d3_event_outbox SET status = 'delivered', receipt_id = :rid,"
                " delivered_at = now() WHERE outbox_id = :id"
            ),
            {"id": row.outbox_id, "rid": record.receipt_id},
        )
        add_log(
            session,
            outbox_id=row.outbox_id,
            event_id=row.event_id,
            action=DeliveryLogAction.RECONCILE_CONFIRM,
            outcome="delivered",
            receipt_id=record.receipt_id,
            worker_id=RECONCILIATION_ACTOR,
        )
        report.add(
            FindingCode.CONFIRMED_AT_DESTINATION,
            Severity.INFO,
            row,
            f"destination already held the event (was {row.status}); marked delivered",
        )

    def _compare(self, session, report, row) -> bool:
        """Look the event up; confirm or report conflict. True when resolved/handled."""
        supported, record = self._lookup(report, row)
        if supported is None:
            return True  # lookup failed (already reported)
        if not supported or record is None:
            return False
        if hashes_equal(record.payload_sha256, row.payload_sha256):
            self._confirm(session, report, row, record)
        else:
            report.add(
                FindingCode.DESTINATION_CONFLICT,
                Severity.CRITICAL,
                row,
                "destination holds this event_id with a different payload hash",
            )
        return True

    # ------------------------------------------------------------------ checks
    def _release_stuck(self, report: OutboxReconciliationReport) -> None:
        for outbox_id in self._ids("status = 'processing' AND lease_expires_at < now()"):
            with self._sessions.begin() as session:
                row = self._lock(session, outbox_id, ("processing",))
                if row is None:
                    continue
                exhausted = row.attempts - row.attempts_at_replay >= self._max_attempts
                status = "dead_letter" if exhausted else "retrying"
                session.execute(
                    text(
                        "UPDATE cdr_d3.d3_event_outbox SET status = :status, lease_owner = NULL,"
                        " lease_token = NULL, lease_expires_at = NULL, next_attempt_at = now(),"
                        " last_error_code = :code, last_error = :detail"
                        " WHERE outbox_id = :id AND status = 'processing'"
                        " AND lease_expires_at < now()"
                    ),
                    {
                        "id": outbox_id,
                        "status": status,
                        "code": ErrorCode.LEASE_EXPIRED.value,
                        "detail": "worker did not complete within its lease",
                    },
                )
                add_log(
                    session,
                    outbox_id=outbox_id,
                    event_id=row.event_id,
                    action=DeliveryLogAction.LEASE_EXPIRED,
                    outcome="dead_lettered" if exhausted else "released",
                    attempt_no=row.attempts,
                    error_code=ErrorCode.LEASE_EXPIRED.value,
                    worker_id=RECONCILIATION_ACTOR,
                )
                if exhausted:
                    report.add(
                        FindingCode.STUCK_PROCESSING_DEAD_LETTERED,
                        Severity.CRITICAL,
                        row,
                        "lease expired and attempt limit reached; manual replay required",
                    )
                else:
                    report.add(
                        FindingCode.STUCK_PROCESSING_RELEASED,
                        Severity.WARNING,
                        row,
                        "lease expired (worker did not complete); released for retry",
                    )

    def _check_undelivered(self, report: OutboxReconciliationReport, stale_after: timedelta):
        ids = self._ids(
            "status IN ('pending', 'retrying') AND created_at <= now() - make_interval(secs => :s)",
            s=stale_after.total_seconds(),
        )
        for outbox_id in ids:
            if outbox_id in report.handled:
                continue
            with self._sessions.begin() as session:
                row = self._lock(session, outbox_id, ("pending", "retrying"))
                if row is None or self._compare(session, report, row):
                    continue
                detail = f"not delivered ({row.status}, {row.attempts} attempt(s))"
                budget_left = row.attempts - row.attempts_at_replay < self._max_attempts
                if row.status == "retrying" and budget_left:
                    made_due = session.execute(
                        text(
                            "UPDATE cdr_d3.d3_event_outbox SET next_attempt_at = now()"
                            " WHERE outbox_id = :id AND next_attempt_at > now()"
                        ),
                        {"id": outbox_id},
                    ).rowcount
                    if made_due:
                        detail += "; retry made due now"
                report.add(FindingCode.UNDELIVERED, Severity.WARNING, row, detail)

    def _check_dead_letters(self, report: OutboxReconciliationReport) -> None:
        for outbox_id in self._ids("status = 'dead_letter'"):
            if outbox_id in report.handled:
                continue  # e.g. dead-lettered by the stuck-lease check in this run
            with self._sessions.begin() as session:
                row = self._lock(session, outbox_id, ("dead_letter",))
                if row is None or self._compare(session, report, row):
                    continue
                report.add(
                    FindingCode.DEAD_LETTER,
                    Severity.CRITICAL,
                    row,
                    f"delivery stopped ({row.last_error_code}); manual replay required",
                )

    def _check_blocked(self, report: OutboxReconciliationReport) -> None:
        with self._sessions() as session:
            rows = session.execute(
                text(
                    f"SELECT {_ROW_COLUMNS} FROM cdr_d3.d3_event_outbox o"  # noqa: S608
                    " WHERE status IN ('pending', 'retrying') AND EXISTS ("
                    "   SELECT 1 FROM cdr_d3.d3_event_outbox d"
                    "   WHERE d.aggregate_key = o.aggregate_key AND d.event_kind = o.event_kind"
                    "   AND d.sequence_no < o.sequence_no AND d.status = 'dead_letter')"
                    f" AND {self._scope()} ORDER BY outbox_id LIMIT :limit"
                ),
                {"prefix": self._prefix, "limit": self._limit},
            ).all()
        for row in rows:
            report.add(
                FindingCode.BLOCKED_BY_DEAD_LETTER,
                Severity.WARNING,
                row,
                "waiting for an earlier dead-lettered event of the same aggregate",
            )

    def _verify_delivered(self, report: OutboxReconciliationReport, redeliver: bool) -> None:
        for outbox_id in self._ids("status = 'delivered' AND reconciled_at IS NULL"):
            with self._sessions.begin() as session:
                row = self._lock(session, outbox_id, ("delivered",))
                if row is None:
                    continue
                supported, record = self._lookup(report, row)
                if not supported:
                    continue
                if record is None:
                    self._missing(session, report, row, redeliver)
                    continue
                if not hashes_equal(record.payload_sha256, row.payload_sha256):
                    report.add(
                        FindingCode.DESTINATION_CONFLICT,
                        Severity.CRITICAL,
                        row,
                        "destination holds this event_id with a different payload hash",
                    )
                    continue
                known = {row.receipt_id, *self._redelivery_receipts(session, row.event_id)}
                if record.receipt_id not in known:
                    report.add(
                        FindingCode.RECEIPT_MISMATCH,
                        Severity.WARNING,
                        row,
                        "destination holds the event under a different receipt",
                    )
                    continue
                session.execute(
                    text(
                        "UPDATE cdr_d3.d3_event_outbox SET reconciled_at = now()"
                        " WHERE outbox_id = :id AND reconciled_at IS NULL"
                    ),
                    {"id": outbox_id},
                )
                report.verified += 1

    @staticmethod
    def _redelivery_receipts(session: Session, event_id: uuid.UUID) -> list[str]:
        return list(
            session.scalars(
                select(OutboxDeliveryLog.receipt_id).where(
                    OutboxDeliveryLog.event_id == event_id,
                    OutboxDeliveryLog.action == DeliveryLogAction.REDELIVERY.value,
                    OutboxDeliveryLog.receipt_id.is_not(None),
                )
            )
        )

    def _missing(self, session, report, row, redeliver: bool) -> None:
        if not redeliver:
            report.add(
                FindingCode.MISSING_AT_DESTINATION,
                Severity.CRITICAL,
                row,
                "delivered event (receipt on record) is no longer at the destination",
            )
            return
        claim = Claim(
            outbox_id=row.outbox_id,
            event_id=row.event_id,
            event_kind=row.event_kind,
            aggregate_key=row.aggregate_key,
            sequence_no=row.sequence_no,
            payload=row.payload,
            payload_sha256=row.payload_sha256,
        )
        destination = self._destinations[row.event_kind]
        try:
            receipt = call_with_timeout(
                destination.deliver, self._timeout, claim.envelope(), timeout_seconds=self._timeout
            )
            problem = receipt_problem(receipt, row.event_id, row.payload_sha256)
        except Exception as exc:  # noqa: BLE001
            code, detail = classify_error(exc)
            problem = f"{code.value}: {detail}"
            receipt = None
        add_log(
            session,
            outbox_id=row.outbox_id,
            event_id=row.event_id,
            action=DeliveryLogAction.REDELIVERY,
            outcome="failed" if problem else "redelivered",
            error_code=None if not problem else "redelivery_failed",
            receipt_id=None if problem else receipt.receipt_id,
            worker_id=RECONCILIATION_ACTOR,
        )
        report.add(
            FindingCode.MISSING_AT_DESTINATION,
            Severity.CRITICAL,
            row,
            "delivered event was missing at the destination; "
            + (f"redelivery failed ({problem})" if problem else "redelivered (new receipt logged)"),
        )


def outbox_metrics(sessions: sessionmaker[Session]) -> dict:
    """Operational metrics (no event contents)."""
    with sessions() as session:
        by_status = session.execute(
            select(EventOutbox.event_kind, EventOutbox.status, func.count())
            .group_by(EventOutbox.event_kind, EventOutbox.status)
            .order_by(EventOutbox.event_kind, EventOutbox.status)
        ).all()
        oldest = session.scalar(
            select(func.extract("epoch", func.now() - func.min(EventOutbox.created_at))).where(
                EventOutbox.status.in_(("pending", "retrying", "processing"))
            )
        )
        expired = session.scalar(
            select(func.count()).where(
                EventOutbox.status == "processing", EventOutbox.lease_expires_at < func.now()
            )
        )
    counts: dict[str, dict[str, int]] = {}
    for kind, status, n in by_status:
        counts.setdefault(kind, {})[status] = n
    return {
        "by_kind_and_status": counts,
        "oldest_undelivered_age_seconds": float(oldest) if oldest is not None else None,
        "expired_leases": expired,
        "dead_letters": sum(c.get("dead_letter", 0) for c in counts.values()),
    }
