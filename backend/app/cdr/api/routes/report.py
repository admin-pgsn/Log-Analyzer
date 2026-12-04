"""Analysis report download: PDF or XLSX with the audit trail (Requirement 12)."""

import hashlib
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request, Response

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import analysis_report_service, audit_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import require_canonical
from app.core.report_names import report_file_name

router = APIRouter(prefix="/analytics", tags=["Analytics"])

MEDIA = {"pdf": "application/pdf",
         "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"}


@router.get("/report", summary="Download an analysis report (PDF or XLSX) with the audit trail (Requirement 12)")
def analysis_report(
    request: Request,
    format: Literal["pdf", "xlsx"] = Query("pdf"),
    number: str | None = Query(None, max_length=40, description="Limit the report to one number; empty = whole case"),
    title: str | None = Query(None, max_length=200),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    settings = get_settings()
    focus = require_canonical(number, "The number") if number else None
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    report = analysis_report_service.build(conn, scope.analyst, f, focus, settings, settings.max_supporting_ids, title=title)
    content = analysis_report_service.render(report, format)
    sha = hashlib.sha256(content).hexdigest()
    name = report_file_name(scope.case_id, "CDR", audit_service.next_report_number(conn, scope.case_id), ext=format)
    # Written AFTER the content exists: the audit row carries the file's hash, so a copy can be verified later.
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.REPORT_EXPORT, resource=request.url.path,
        parameters={"format": format, "number": focus, "sha256": sha, "file_name": name, "size_bytes": len(content),
                    "audit_events_listed": report["audit"]["listed"], **window.as_dict()},
        result_count=report["frequency"]["totals"]["total_records"],
    )
    return Response(content=content, media_type=MEDIA[format], headers={
        "Content-Disposition": f'attachment; filename="{name}"', "X-Report-SHA256": sha, "Cache-Control": "no-store"})
