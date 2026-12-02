"""D2-09 – multi-number / multi-IMEI analysis."""

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import DeviceAssociationsResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, devices_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/device-associations", response_model=DeviceAssociationsResponse,
            summary="Number ↔ IMEI / IMSI associations (D2-09)")
def device_associations(
    request: Request,
    number: str | None = Query(None, max_length=40),
    imei: str | None = Query(None, max_length=40),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    focus = require_canonical(number, "The number") if number else None
    imei = imei.strip() if imei else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = devices_service.device_associations(
        conn, f, number=focus, imei=imei, max_ids=get_settings().max_supporting_ids
    )
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.DEVICES, resource=request.url.path,
        parameters={"number": focus, "imei": imei, **window.as_dict()},
        result_count=len(result["number_to_imeis"]),
    )
    return {"case_id": scope.case_id, "window": window.as_dict(),
            "filters": {"number": focus, "imei": imei}, **result}
