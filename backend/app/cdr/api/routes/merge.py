"""Multi-number and multi-IMEI merge analysis (Requirement 10)."""

from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, parse_number_list, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, merge_service
from app.cdr.services.audit_service import AuditActions

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/merge", summary="Merge analysis of several numbers, IMEIs and IMSIs of one subject (Requirement 10)")
def merge_analysis(
    request: Request,
    numbers: list[str] | None = Query(None, description="Numbers of the group (repeated or comma-separated)"),
    imeis: list[str] | None = Query(None, description="IMEIs of the group"),
    imsis: list[str] | None = Query(None, description="IMSIs of the group"),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    group = merge_service.normalise_group(parse_number_list(numbers), parse_number_list(imeis), parse_number_list(imsis))
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = merge_service.analyse_merge(conn, f, group, ZoneInfo(get_settings().timezone_name))
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.MERGE, resource=request.url.path,
        parameters={"numbers": len(group["numbers"]), "imeis": len(group["imeis"]), "imsis": len(group["imsis"]),
                    **window.as_dict()},
        result_count=result["totals"]["records"],
    )
    return {"case_id": scope.case_id, "window": window.as_dict(), **result}
