"""Security audit events through the existing transactional outbox (Step 7, Stage 7.7).

Reuses ``app.cdr.outbox.writer.append_event`` (Step 4) and the Step 6 dispatcher, so security
events reach the shared audit store (C-05, PROPOSED) with the same delivery guarantees as
every other D3 event: append-only, ordered, retried, never reported delivered without a
receipt.

Events and their payload (``details``) - never credentials, token contents, identifiers,
display names or file contents:

* ``security.authentication_failed`` - reason code, request id; AGGREGATED per minute
  (first failure written immediately, the rest counted and written as one summary event when
  the next minute starts), so floods of bad requests produce a bounded number of events;
* ``security.port_unavailable`` - port name, reason code; aggregated the same way per port;
* ``security.access_denied`` / ``security.case_access_denied`` - actor (subject id, decision
  D-05 PROPOSED), operation, resource type/id, case id, decision id, reason, request id;
* ``identifier.unmasked`` - written BEFORE unmasked data is produced; failure refuses the
  unmasking (strict);
* ``evidence.accessed`` / ``report.exported`` (custody) are written by
  ``app.cdr.security.protected_files`` before the first byte.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from app.cdr.core.location_config import Settings
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.security.context import Principal, RecordedDecision, SecurityContext

logger = logging.getLogger("d3.security")

ANONYMOUS = "anonymous"


def _minute(now: datetime) -> datetime:
    return now.replace(second=0, microsecond=0)


class _Window:
    def __init__(self, start: datetime) -> None:
        self.start = start
        self.count = 0
        self.reasons: dict[str, int] = {}


class SecurityAuditor:
    def __init__(
        self,
        sessions: sessionmaker[Session],
        *,
        aggregate_prefix: str = "security",
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._sessions = sessions
        self._prefix = aggregate_prefix
        self._clock = clock
        self._lock = threading.Lock()
        self._windows: dict[str, _Window] = {}

    @classmethod
    def from_settings(cls, settings: Settings) -> SecurityAuditor | None:
        if settings.database_url is None:
            return None
        from app.cdr.db.location_session import engine_from_settings, make_session_factory

        return cls(make_session_factory(engine_from_settings(settings)))

    # ------------------------------------------------------------------ writing
    def _write(
        self,
        event_type: EventType,
        *,
        actor: str,
        target_type: str,
        target_id: str,
        case_id: str | None,
        details: dict[str, Any],
    ) -> None:
        with self._sessions.begin() as session:
            append_event(
                session,
                event_type=event_type,
                aggregate_key=f"{self._prefix}:{event_type.value}",
                actor=actor,
                target_type=target_type,
                target_id=target_id,
                case_id=case_id,
                details=details,
            )

    def _aggregated(self, key: str, event_type: EventType, reason: str, details: dict) -> None:
        """First event of a minute is written now; later ones are summarised next minute."""
        now = _minute(self._clock())
        to_write: list[dict] = []
        with self._lock:
            window = self._windows.get(key)
            if window is None or window.start != now:
                if window is not None and window.count > 1:
                    to_write.append(
                        details
                        | {
                            "aggregated": True,
                            "window_start": window.start.isoformat(),
                            "count": window.count - 1,  # the first one was already written
                            "reasons": dict(window.reasons),
                        }
                    )
                window = self._windows[key] = _Window(now)
                first = True
            else:
                first = False
            window.count += 1
            window.reasons[reason] = window.reasons.get(reason, 0) + 1
        if first:
            to_write.append(
                details
                | {
                    "aggregated": False,
                    "window_start": now.isoformat(),
                    "count": 1,
                    "reasons": {reason: 1},
                }
            )
        for payload in to_write:
            self._write(
                event_type,
                actor=ANONYMOUS,
                target_type="security",
                target_id=key,
                case_id=None,
                details=payload,
            )

    # ------------------------------------------------------------------ hooks (dependencies)
    def authentication_failed(self, *, reason: str, request_id: str | None) -> None:
        self._aggregated(
            "authentication",
            EventType.SECURITY_AUTHENTICATION_FAILED,
            reason,
            {"reason": reason, "request_id": request_id},
        )

    def port_unavailable(
        self,
        *,
        port: str,
        reason: str,
        request_id: str | None,
        principal: Principal | None = None,
    ) -> None:
        self._aggregated(
            f"port:{port}",
            EventType.SECURITY_PORT_UNAVAILABLE,
            reason,
            {"port": port, "reason": reason, "request_id": request_id},
        )

    def access_denied(
        self, *, ctx: SecurityContext, decision: RecordedDecision, operation: str
    ) -> None:
        event_type = (
            EventType.SECURITY_CASE_ACCESS_DENIED
            if decision.kind == "case_access"
            else EventType.SECURITY_ACCESS_DENIED
        )
        self._write(event_type, **self._decision_fields(ctx, decision, operation, "denied"))

    def identifier_unmasked(self, *, ctx: SecurityContext, decision: RecordedDecision) -> None:
        self._write(
            EventType.IDENTIFIER_UNMASKED,
            **self._decision_fields(ctx, decision, decision.subject, "allowed"),
        )

    @staticmethod
    def _decision_fields(
        ctx: SecurityContext, decision: RecordedDecision, operation: str, outcome: str
    ) -> dict[str, Any]:
        return {
            "actor": ctx.principal.subject_id,
            "target_type": decision.resource_type,
            "target_id": decision.resource_id or "none",
            "case_id": decision.case_id,
            "details": {
                "outcome": outcome,
                "operation": operation,
                "decision_kind": decision.kind,
                "decision_subject": decision.subject,
                "reason": decision.reason,
                "decision_id": decision.decision_id,
                "request_id": ctx.request_id,
                "principal_kind": ctx.principal.kind.value,
                "sample_principal": ctx.principal.sample,
            },
        }
