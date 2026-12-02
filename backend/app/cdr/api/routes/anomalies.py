"""D2-10 – communication anomaly indicators."""

from dataclasses import replace

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import AnomaliesResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import anomalies_service, audit_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/communication-anomalies", response_model=AnomaliesResponse,
            summary="Explainable communication anomaly indicators (D2-10)")
def communication_anomalies(
    request: Request,
    number: str | None = Query(None, max_length=40, description="Limit evaluation to one number"),
    burst_min_records: int | None = Query(None, ge=2, le=1000),
    burst_window_minutes: int | None = Query(None, ge=1, le=1440),
    high_freq_pair_daily: int | None = Query(None, ge=2, le=10000),
    bulk_sms_min_messages: int | None = Query(None, ge=2, le=100000),
    bulk_sms_min_recipients: int | None = Query(None, ge=2, le=100000),
    change_ratio: float | None = Query(None, gt=1, le=100),
    change_min_count: int | None = Query(None, ge=1, le=100000),
    hour_shift_night_delta: float | None = Query(None, gt=0, le=1),
    imei_multi_number_min: int | None = Query(None, ge=2, le=100),
    number_multi_imei_min: int | None = Query(None, ge=2, le=100),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    s = get_settings()
    overrides = {k: v for k, v in {
        "burst_min_records": burst_min_records, "burst_window_minutes": burst_window_minutes,
        "high_freq_pair_daily": high_freq_pair_daily, "bulk_sms_min_messages": bulk_sms_min_messages,
        "bulk_sms_min_recipients": bulk_sms_min_recipients, "change_ratio": change_ratio,
        "change_min_count": change_min_count, "hour_shift_night_delta": hour_shift_night_delta,
        "imei_multi_number_min": imei_multi_number_min, "number_multi_imei_min": number_multi_imei_min,
    }.items() if v is not None}
    thresholds = replace(s.anomaly, **overrides)
    focus = require_canonical(number, "The number") if number else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = anomalies_service.detect(
        conn, f, focus=focus, tz=s.tz, thresholds=thresholds,
        day_start=s.day_start_hour, night_start=s.night_start_hour,
    )
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.ANOMALIES,
        resource=request.url.path, parameters={"number": focus, "overrides": overrides, **window.as_dict()},
        result_count=len(result["findings"]),
    )
    return {"case_id": scope.case_id, "number": focus, "window": window.as_dict(), **result}
