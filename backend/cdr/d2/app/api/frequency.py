"""D2-06 – frequency & duration, plus the case summary used by the dashboard."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.api.deps import Window, time_window
from app.config import get_settings
from app.db import get_db
from app.repositories import cdr_repository as repo
from app.repositories.cdr_repository import CdrFilters
from app.schemas.analytics import FrequencyResponse, SummaryResponse
from app.security.auth import CaseScope, case_scope
from app.services import audit_service, frequency_service
from app.services.audit_service import AuditActions
from app.utils.msisdn import require_canonical

router = APIRouter(prefix="/api/cdr/analytics", tags=["Analytics"])


@router.get("/frequency", response_model=FrequencyResponse, summary="Frequency and duration analysis (D2-06)")
def frequency(
    request: Request,
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    number: str | None = Query(None, max_length=40, description="Analyse one number (directions relative to it)"),
    comm_category: Literal["call", "sms", "data", "unknown"] | None = Query(None),
    conn=Depends(get_db),
):
    focus = require_canonical(number, "The number") if number else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end, comm_category=comm_category,
                   numbers_any=[focus] if focus else None)
    result = frequency_service.frequency(conn, f, focus, get_settings().timezone_name)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.FREQUENCY, resource=request.url.path,
        parameters={"number": focus, "comm_category": comm_category, **window.as_dict()},
        result_count=result["totals"]["total_records"],
    )
    return {"case_id": scope.case_id, "number": focus, "window": window.as_dict(), **result}


@router.get("/summary", response_model=SummaryResponse, summary="Case / number summary (dashboard)")
def summary(
    request: Request,
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    number: str | None = Query(None, max_length=40),
    conn=Depends(get_db),
):
    focus = require_canonical(number, "The number") if number else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end,
                   numbers_any=[focus] if focus else None)
    result = repo.case_overview(conn, f)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.SUMMARY, resource=request.url.path,
        parameters={"number": focus, **window.as_dict()}, result_count=result["total_records"],
    )
    return {"case_id": scope.case_id, "number": focus, "window": window.as_dict(), "summary": result}
