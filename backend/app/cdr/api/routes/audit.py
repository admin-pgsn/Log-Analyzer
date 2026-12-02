"""Read access to the audit trail of one case."""

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.db.audit_store import audit_connection
from app.cdr.db.connections import get_db
from app.cdr.repositories import audit_repository
from app.cdr.schemas.search import AuditListResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service
from app.cdr.services.audit_service import AuditActions

router = APIRouter(prefix="", tags=["Audit"])


@router.get("/audit-events", response_model=AuditListResponse, summary="Audit events for a case")
def audit_events(
    request: Request,
    limit: int = Query(50, ge=1, le=500),
    offset: int = Query(0, ge=0),
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    with audit_connection(conn) as store:
        items, total = audit_repository.list_events(store, scope.case_id, limit, offset)
    audit_service.record(conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.AUDIT_VIEW,
                         resource=request.url.path, result_count=len(items))
    return {"case_id": scope.case_id, "items": items, "total": total}
