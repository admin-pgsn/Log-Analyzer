"""D2-05 – direct and indirect link analysis."""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request

from app.cdr.api.deps import Window, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import LinksResponse
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, links_service
from app.cdr.services.audit_service import AuditActions

router = APIRouter(prefix="/analytics", tags=["Analytics"])


@router.get("/links", response_model=LinksResponse, summary="Direct and multi-hop link analysis (D2-05)")
def link_analysis(
    request: Request,
    entity: str = Query(..., min_length=1, max_length=40, description="Starting number, IMEI or IMSI"),
    entity_type: Literal["number", "imei", "imsi"] = Query("number"),
    max_depth: int = Query(2, ge=1, le=4),
    max_nodes: int = Query(200, ge=1, le=1000),
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    conn=Depends(get_db),
):
    f = CdrFilters(case_id=scope.case_id, start=window.start, end=window.end)
    result = links_service.analyse_links(
        conn, f, entity=entity, entity_type=entity_type, max_depth=max_depth,
        max_nodes=max_nodes, max_ids=get_settings().max_supporting_ids,
    )
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.LINKS, resource=request.url.path,
        parameters={"entity": entity, "entity_type": entity_type, "max_depth": max_depth, **window.as_dict()},
        result_count=len(result["entities"]),
    )
    return {"case_id": scope.case_id, "max_depth": max_depth, "window": window.as_dict(), **result}
