"""D2-08 – communication behaviour profile."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import BehaviourResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, behaviour_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/behaviour", response_model=BehaviourResponse, summary="Communication behaviour profile (D2-08)")
def behaviour(
    request: Request,
    number: str = Query(..., min_length=1, max_length=40),
    day_start_hour: int | None = Query(None, ge=0, le=23, description="Default DAY_START_HOUR (6)"),
    night_start_hour: int | None = Query(None, ge=1, le=24, description="Default NIGHT_START_HOUR (22)"),
    period: Literal["week", "month"] = Query("week"),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    s = get_settings()
    day_start = s.day_start_hour if day_start_hour is None else day_start_hour
    night_start = s.night_start_hour if night_start_hour is None else night_start_hour
    if day_start >= night_start:
        raise ValueError("day_start_hour must be earlier than night_start_hour.")
    focus = require_canonical(number, "The number")
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = behaviour_service.behaviour(conn, f, focus, s.tz, day_start, night_start, period)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.BEHAVIOUR, resource=request.url.path,
        parameters={"number": focus, "day_start_hour": day_start, "night_start_hour": night_start,
                    "period": period, **window.as_dict()},
        result_count=result["totals"]["total_records"],
    )
    return {"case_id": scope.case_id, "number": focus, "window": window.as_dict(), **result}
