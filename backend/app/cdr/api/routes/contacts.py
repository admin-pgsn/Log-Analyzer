"""D2-07 – top contacts and common contacts."""

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, parse_number_list, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import CommonContactsResponse, TopContactsResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, contacts_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/top-contacts", response_model=TopContactsResponse, summary="Top contacts (D2-07)")
def top_contacts(
    request: Request,
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    number: str | None = Query(None, max_length=40,
                               description="Contacts of this number. Omit for the most active numbers in the case."),
    limit: int = Query(10, ge=1, le=100),
    conn=Depends(get_db),
):
    focus = require_canonical(number, "The number") if number else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end,
                   numbers_any=[focus] if focus else None)
    result = contacts_service.top_contacts(conn, f, focus, limit, get_settings().max_supporting_ids)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.TOP_CONTACTS,
        resource=request.url.path, parameters={"number": focus, "limit": limit, **window.as_dict()},
        result_count=len(result["contacts"]),
    )
    return {"case_id": scope.case_id, "searched_number": focus, "window": window.as_dict(), **result}


@router.get("/common-contacts", response_model=CommonContactsResponse, summary="Common contacts comparison (D2-07)")
def common_contacts(
    request: Request,
    numbers: list[str] = Query(..., description="Two to ten numbers, repeated or comma-separated"),
    min_shared: int | None = Query(None, ge=2, description="Minimum subscribers sharing a contact (default: all)"),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    subs: list[str] = []
    for n in parse_number_list(numbers):
        norm = require_canonical(n, "Each compared number")  # 422 for short codes, landlines, ...
        if norm not in subs:
            subs.append(norm)
    if not 2 <= len(subs) <= 10:
        raise ValueError("Provide between 2 and 10 distinct subscriber numbers.")
    shared = min(min_shared or len(subs), len(subs))
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = contacts_service.common_contacts(conn, f, subs, shared, get_settings().max_supporting_ids)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.COMMON_CONTACTS,
        resource=request.url.path, parameters={"numbers": subs, "min_shared": shared, **window.as_dict()},
        result_count=len(result["common_contacts"]),
    )
    return {"case_id": scope.case_id, "numbers": subs, "min_shared": shared, "window": window.as_dict(), **result}
