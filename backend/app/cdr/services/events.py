"""D3-11 audit trail view and D3-12 chain-of-custody view (read-only, Phase 1).

Both read through the Step 8 ports (C-05 ``AuditQuery`` / C-06 ``CustodyQuery``, PROPOSED)
with a ``CallerContext`` for the case; there is no second audit system and nothing can be
edited. String values that look like identifiers (long digit runs) are masked before
display. The custody view never manufactures events: when an expected step is not in the
returned history, it is reported as MISSING, and an incomplete page is reported as such.
"""

from __future__ import annotations

import re
from datetime import datetime

from app.cdr.integrations.models import EventFilter
from app.cdr.integrations.sources import CallerContext, PageRequest
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.errors import ServiceRefused

DIGITS = re.compile(r"\d{7,}")
MAX_DEPTH = 6
# Expected custody steps of a D3-stored file (Phase 0 Steps 4/5 events).
UPLOAD_CHAIN = ["file.staged", "file.quarantined", "file.validated", "file.scanned"]
RELEASE_CHAIN = ["file.release_approved", "file.released"]
GENERATED_CHAIN = ["file.staged", "file.finalized"]


def _mask(value, depth: int = 0):
    if depth > MAX_DEPTH:
        return "[nested]"
    if isinstance(value, str):
        return DIGITS.sub(
            lambda m: m.group(0)[:2] + "X" * (len(m.group(0)) - 5) + m.group(0)[-3:], value
        )
    if isinstance(value, dict):
        return {k: _mask(v, depth + 1) for k, v in value.items()}
    if isinstance(value, list | tuple):
        return [_mask(v, depth + 1) for v in value]
    return value


def _event(view) -> dict:
    details = dict(view.details or {})
    return {
        "event_id": str(view.event_id),
        "event_kind": view.event_kind,
        "event_type": view.event_type,
        "occurred_at": view.occurred_at.isoformat(),
        "source_module": view.source_module,
        "actor": view.actor,
        "effective_identity": details.get("on_behalf_of") or view.actor,
        "via_service": details.get("via_service"),
        "case_id": view.case_id,
        "target": {"type": view.target.type, "id": view.target.id},
        "outcome": details.get("result") or details.get("status") or details.get("outcome"),
        "correlation": {
            "request_id": details.get("request_id"),
            "decision_id": details.get("decision_id"),
            "receipt_id": view.receipt_id,
        },
        "details": _mask(details),
    }


def _filter(time_from, time_to, event_type, target_type, target_id) -> EventFilter:
    for value in (time_from, time_to):
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ServiceRefused("timestamp_without_offset")
    if time_from and time_to and time_to <= time_from:
        raise ServiceRefused("time_range_invalid")
    try:
        return EventFilter(
            time_from=time_from,
            time_to=time_to,
            event_types=(event_type,) if event_type else None,
            target_type=target_type,
            target_id=target_id,
        )
    except Exception:  # noqa: BLE001 - never echo the value
        raise ServiceRefused("filter_invalid") from None


class EventViewService:
    def __init__(self, runtime) -> None:
        self._gateway = runtime.gateway

    def audit(
        self,
        ctx: SecurityContext,
        case_id: str,
        *,
        time_from: datetime | None,
        time_to: datetime | None,
        event_type: str | None,
        target_type: str | None,
        target_id: str | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[dict], str | None]:
        caller = CallerContext.for_case(ctx, ProtectedOperation.AUDIT_READ, case_id)
        page = self._gateway.audit_query(
            caller,
            _filter(time_from, time_to, event_type, target_type, target_id),
            PageRequest(limit=limit, cursor=cursor),
        )
        return [_event(e) for e in page.items], page.next_cursor

    def custody(
        self,
        ctx: SecurityContext,
        case_id: str,
        *,
        evidence_ref: str | None,
        time_from: datetime | None,
        time_to: datetime | None,
        event_type: str | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[dict], str | None, dict]:
        caller = CallerContext.for_case(ctx, ProtectedOperation.CUSTODY_READ, case_id)
        page = self._gateway.custody_history(
            caller,
            evidence_ref,
            _filter(time_from, time_to, event_type, None, None),
            PageRequest(limit=limit, cursor=cursor),
        )
        events = sorted(
            (_event(e) for e in page.items), key=lambda e: (e["occurred_at"], e["event_id"])
        )
        completeness = {"complete_page": page.next_cursor is None, "missing_steps": []}
        if evidence_ref and page.next_cursor is None and not any((time_from, time_to, event_type)):
            seen = {e["event_type"] for e in events}
            if any(t.startswith("file.") for t in seen):
                expected = (
                    GENERATED_CHAIN
                    if "file.finalized" in seen and "file.quarantined" not in seen
                    else UPLOAD_CHAIN
                    + (
                        RELEASE_CHAIN
                        if "file.release_approved" in seen or "file.released" in seen
                        else []
                    )
                )
                completeness["missing_steps"] = [t for t in expected if t not in seen]
        completeness["notice"] = (
            "Only events recorded in the custody store are shown; none are reconstructed. "
            + (
                "A step expected for this item is MISSING from the record."
                if completeness["missing_steps"]
                else ""
            )
        ).strip()
        return events, page.next_cursor, completeness
