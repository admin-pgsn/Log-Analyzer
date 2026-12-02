"""Best-effort notifications (C-12, PROPOSED) - Phase 0 Step 8, decision O-10.

* Notifications are sent only AFTER the related transaction has committed:
  ``schedule_after_commit`` attaches the delivery to the session's commit; a rollback sends
  nothing.
* A failed notification never undoes that transaction, and it is never silently discarded
  (mandatory condition 3):
  1. the failure is written as an audit event ``notification.failed`` to D3's own outbox in
     a NEW transaction - the outbox keeps it even while the shared audit store (C-05) is
     unavailable, and the Step 6 dispatcher delivers it later;
  2. if even that write fails, a redacted CRITICAL log line with the code
     ``NOTIFICATION_FAILURE_UNRECORDED`` is emitted (documented limitation, SECURITY.md).
* Notifications and failure records carry no identifiers (``Notification`` validation).

The event type is defined here so that the frozen Step 4 outbox writer stays unchanged;
``append_event`` accepts it (it is an audit event: not in the custody set).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from sqlalchemy import event
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.integrations.gateway import IntegrationGateway
from app.cdr.integrations.models import Notification
from app.cdr.integrations.sources import SourceError
from app.cdr.outbox.writer import append_event

logger = logging.getLogger("d3.notifications")

SYSTEM_ACTOR = "d3-system"
UNRECORDED_CODE = "NOTIFICATION_FAILURE_UNRECORDED"


class NotificationEventType(StrEnum):
    NOTIFICATION_FAILED = "notification.failed"


class DeliveryOutcome(StrEnum):
    DELIVERED = "delivered"
    DUPLICATE = "duplicate"
    FAILED_RECORDED = "failed_recorded"
    FAILED_UNRECORDED = "failed_unrecorded"


@dataclass(frozen=True)
class NotificationResult:
    outcome: DeliveryOutcome
    receipt_id: str | None = None
    reason: str | None = None


def deliver_notification(
    gateway: IntegrationGateway,
    notification: Notification,
    *,
    sessions: sessionmaker[Session],
    actor: str = SYSTEM_ACTOR,
    aggregate_prefix: str = "notification",
) -> NotificationResult:
    """Send one notification; on failure record it (never raise for a delivery failure)."""
    if not isinstance(notification, Notification):
        raise ValueError("a Notification is required")
    try:
        receipt = gateway.notify(notification)
    except Exception as exc:  # noqa: BLE001 - any delivery failure is recorded, not raised
        reason = exc.code if isinstance(exc, SourceError) else "error"
        return _record_failure(notification, reason, sessions, actor, aggregate_prefix)
    outcome = DeliveryOutcome.DUPLICATE if receipt.duplicate else DeliveryOutcome.DELIVERED
    return NotificationResult(outcome, receipt.receipt_id)


def _record_failure(
    notification: Notification,
    reason: str,
    sessions: sessionmaker[Session],
    actor: str,
    aggregate_prefix: str,
) -> NotificationResult:
    details: dict[str, Any] = {
        "kind": notification.kind,
        "severity": notification.severity.value,
        "reason": reason,
        "dedup_key": notification.dedup_key,
    }
    try:
        with sessions.begin() as session:
            append_event(
                session,
                event_type=NotificationEventType.NOTIFICATION_FAILED,  # type: ignore[arg-type]
                aggregate_key=f"{aggregate_prefix}:{notification.dedup_key}",
                actor=actor,
                target_type=notification.reference_type,
                target_id=notification.reference_id,
                case_id=notification.case_id,
                details=details,
            )
    except Exception as exc:  # noqa: BLE001 - last resort: an explicit, redacted log line
        logger.critical(
            "%s kind=%s severity=%s reason=%s record_error=%s",
            UNRECORDED_CODE,
            notification.kind,
            notification.severity.value,
            reason,
            type(exc).__name__,
        )
        return NotificationResult(DeliveryOutcome.FAILED_UNRECORDED, reason=reason)
    logger.warning(
        "notification failed and was recorded (kind=%s reason=%s)", notification.kind, reason
    )
    return NotificationResult(DeliveryOutcome.FAILED_RECORDED, reason=reason)


def schedule_after_commit(
    session: Session,
    gateway: IntegrationGateway,
    notification: Notification,
    *,
    sessions: sessionmaker[Session],
    results: list[NotificationResult] | None = None,
    **kwargs: Any,
) -> None:
    """Deliver ``notification`` only once ``session`` commits (never on rollback)."""
    if not isinstance(notification, Notification):
        raise ValueError("a Notification is required")

    def _after_commit(_session: Session) -> None:
        result = deliver_notification(gateway, notification, sessions=sessions, **kwargs)
        if results is not None:
            results.append(result)

    def _after_rollback(_session: Session, _previous: Any = None) -> None:
        if event.contains(session, "after_commit", _after_commit):
            event.remove(session, "after_commit", _after_commit)

    event.listen(session, "after_commit", _after_commit, once=True)
    event.listen(session, "after_soft_rollback", _after_rollback, once=True)
