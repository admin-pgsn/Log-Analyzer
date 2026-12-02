"""D2-04 – communication graph."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.integrations.identity import IdentityProvider, get_identity_provider
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import GraphResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, graph_service
from app.cdr.services.audit_service import AuditActions

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/graph", response_model=GraphResponse, summary="Communication network graph (D2-04)")
def communication_graph(
    request: Request,
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    number: str | None = Query(None, max_length=40, description="Focus number (exact, canonical under the active MSISDN rule)"),
    depth: int = Query(1, ge=1, le=2, description="Hops from the focus number"),
    comm_category: Literal["call", "sms", "data", "unknown"] | None = Query(None),
    min_records: int = Query(1, ge=1, description="Hide edges with fewer records"),
    max_edges: int = Query(300, ge=1, le=2000),
    identity: IdentityProvider = Depends(get_identity_provider),
    conn=Depends(get_db),
):
    f = CdrFilters(case_id=scope.case_id, comm_category=comm_category, start=window.start, end=window.end)
    result = graph_service.build_graph(
        conn, f, identity, focus=number, depth=depth, min_records=min_records,
        max_edges=max_edges, max_ids=get_settings().max_supporting_ids,
    )
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.GRAPH, resource=request.url.path,
        parameters={"number": number, "depth": depth, "comm_category": comm_category, "min_records": min_records,
                    **window.as_dict()},
        result_count=len(result["edges"]),
    )
    return {"case_id": scope.case_id, "window": window.as_dict(), **result}
