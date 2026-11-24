"""D2-01 / D2-02 / D2-03 – search, record access, export, case list."""

from __future__ import annotations

import csv
import io
from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse

from app.cdr.api.deps import Window, parse_number_list, time_window
from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db
from app.cdr.integrations.geo import EXPECTED_CONTRACT, GeoQuery, get_geo_provider
from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.schemas.analytics import GeoStatusResponse
from app.cdr.schemas.search import (
    CaseListResponse, CdrRecordDetail, FilterOptionsResponse, SearchResponse,
)
from app.cdr.security.analyst_auth import (
    Analyst, CaseAccessPolicy, CaseScope, case_scope, get_case_access_policy, get_current_analyst,
)
from app.cdr.services import audit_service, search_service
from app.cdr.services.audit_service import AuditActions
from app.cdr.utils.msisdn import resolve_rule

router = APIRouter(prefix="", tags=["Search & Records"])

SortBy = Literal[
    "start_timestamp", "timestamp", "record_id", "a_party", "b_party", "duration_seconds", "call_type",
    "imei", "imsi", "cell_id", "lac", "network_type", "source_operator",
]
EXPORT_MAX_ROWS = 50_000


def search_filters(
    scope: CaseScope = Depends(case_scope),
    window: Window = Depends(time_window),
    number: str | None = Query(None, max_length=40, description="Phone number (A or B party)"),
    number_match: Literal["exact", "partial"] = Query("partial"),
    party_role: Literal["any", "a_party", "b_party"] = Query("any"),
    counterparty: str | None = Query(None, max_length=40, description="With `number`: only records between the two"),
    imei: str | None = Query(None, max_length=40),
    imsi: str | None = Query(None, max_length=40),
    call_type: str | None = Query(None, max_length=30),
    direction: Literal["incoming", "outgoing", "unknown"] | None = Query(None),
    comm_category: Literal["call", "sms", "data", "unknown"] | None = Query(None),
    cell_id: str | None = Query(None, max_length=100),
    tower_id: str | None = Query(None, max_length=100, description="Legacy alias of cell_id"),
    lac: str | None = Query(None, max_length=50),
    network_type: str | None = Query(None, max_length=30),
    operator: str | None = Query(None, max_length=150),
    record_ids: list[str] | None = Query(None, description="Comma-separated or repeated record ids (max 1000)"),
    msisdn_rule: str | None = Query(
        None, max_length=30,
        description="MSISDN rule for `number` / `counterparty`: in-msisdn.v1 (India, the default) or "
                    "np-msisdn.v1 (Nepal, legacy). Default: the deployment's active rule."),
) -> CdrFilters:
    rule = resolve_rule(msisdn_rule)  # ValueError -> HTTP 422 for an unknown rule
    ids = parse_number_list(record_ids)
    if len(ids) > 1000:
        raise ValueError("At most 1000 record_ids may be requested at once.")
    return CdrFilters(
        case_id=scope.case_id, number=number, number_match=number_match, party_role=party_role,
        counterparty=counterparty, imei=imei, imsi=imsi, call_type=call_type, direction=direction,
        comm_category=comm_category, cell_id=cell_id or tower_id, lac=lac, network_type=network_type,
        operator=operator, start=window.start, end=window.end, record_ids=ids,
        msisdn_rule=rule if msisdn_rule else None,
    )


def geo_query(
    geo_lat: float | None = Query(None, description="Requires Developer 3 geo API"),
    geo_lon: float | None = Query(None),
    geo_radius_m: float | None = Query(None),
    geo_area_id: str | None = Query(None, max_length=100),
) -> GeoQuery:
    return GeoQuery(lat=geo_lat, lon=geo_lon, radius_m=geo_radius_m, area_id=geo_area_id)


def _applied(f: CdrFilters) -> dict:
    d = {k: v for k, v in f.__dict__.items() if v not in (None, "", [], "any") and k != "case_id"}
    if "number" not in d:
        d.pop("number_match", None)
    return d


@router.get("/search", response_model=SearchResponse, summary="Advanced CDR search (D2-01)")
def search_cdr(
    request: Request,
    filters: CdrFilters = Depends(search_filters),
    geo: GeoQuery = Depends(geo_query),
    scope: CaseScope = Depends(case_scope),
    page: int = Query(1, ge=1),
    page_size: int = Query(25, ge=1, le=500),
    limit: int | None = Query(None, ge=1, le=500, description="Legacy: overrides page_size"),
    offset: int | None = Query(None, ge=0, description="Legacy: overrides page (must align with limit)"),
    sort_by: SortBy = Query("start_timestamp"),
    sort_order: Literal["asc", "desc"] = Query("desc"),
    conn=Depends(get_db),
):
    if limit is not None:
        page_size = limit
    if offset is not None:
        page = offset // page_size + 1
    geo_info = search_service.apply_geo(filters, geo, get_geo_provider())
    result = search_service.search(
        conn, filters, page=page, page_size=page_size, sort_by=sort_by, sort_order=sort_order
    )
    applied = _applied(filters)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.SEARCH,
        resource=request.url.path, parameters={**applied, "page": page, "page_size": page_size,
                                               "sort_by": sort_by, "sort_order": sort_order},
        result_count=result["total"],
    )
    return {"case_id": scope.case_id, "applied_filters": applied, "geo_filter": geo_info, **result}


@router.get("/search/export", summary="Export search results as CSV (audited)")
def export_search(
    request: Request,
    filters: CdrFilters = Depends(search_filters),
    geo: GeoQuery = Depends(geo_query),
    scope: CaseScope = Depends(case_scope),
    sort_by: SortBy = Query("start_timestamp"),
    sort_order: Literal["asc", "desc"] = Query("desc"),
    conn=Depends(get_db),
):
    search_service.apply_geo(filters, geo, get_geo_provider())
    rows, total = search_service.export_rows(conn, filters, sort_by, sort_order, EXPORT_MAX_ROWS)
    columns = ["record_id", "case_id", "import_id", "a_party", "b_party", "start_timestamp", "end_timestamp",
               "duration_seconds", "call_type", "direction", "comm_category", "imei", "imsi", "cell_id", "lac",
               "network_type", "source_operator", "source_file"]
    buf = io.StringIO()
    writer = csv.DictWriter(buf, fieldnames=columns, extrasaction="ignore")
    writer.writeheader()
    for r in rows:
        writer.writerow({k: (r[k].isoformat() if hasattr(r[k], "isoformat") else r[k]) for k in columns})
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.EXPORT,
        resource=request.url.path, parameters={**_applied(filters), "format": "csv"}, result_count=len(rows),
    )
    headers = {
        "Content-Disposition": f'attachment; filename="cdr_{scope.case_id}_export.csv"',
        "X-Total-Matching": str(total),
        "X-Exported-Rows": str(len(rows)),
    }
    return StreamingResponse(iter([buf.getvalue()]), media_type="text/csv", headers=headers)


@router.get("/records/{record_id}", response_model=CdrRecordDetail, summary="Single record with original source values")
def get_record(
    record_id: str,
    request: Request,
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    record = search_service.get_record(conn, scope.case_id, record_id)
    audit_service.record(
        conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.RECORD_ACCESS,
        resource=request.url.path, parameters={"record_id": record_id}, result_count=1,
    )
    return record


@router.get("/cases", response_model=CaseListResponse, summary="Cases visible to the analyst")
def list_cases(
    request: Request,
    analyst: Analyst = Depends(get_current_analyst),
    policy: CaseAccessPolicy = Depends(get_case_access_policy),
    conn=Depends(get_db),
):
    cases = [c for c in repo.list_cases(conn) if policy.can_access(analyst, c["case_id"])]
    if get_settings().auth_mode == "session":
        # In the merged application the list is the open case only, like the case list of IPDR Analysis (the forwarding proxy used
        # to filter D2's list this way): a case without records yet is still listed (with none), so the screens open on it.
        open_case = request.state.cdr_claims["case_id"]
        cases = [c for c in cases if c["case_id"] == open_case] or [
            {"case_id": open_case, "created_at": None, "record_count": 0, "first_record_at": None, "last_record_at": None}]
    audit_service.record(conn, analyst, case_id=None, action_type=AuditActions.CASE_LIST,
                         resource=request.url.path, result_count=len(cases))
    return {"items": cases}


@router.get("/filter-options", response_model=FilterOptionsResponse, summary="Distinct values for filter dropdowns")
def filter_options(scope: CaseScope = Depends(case_scope), conn=Depends(get_db)):
    return {"case_id": scope.case_id, **repo.filter_options(conn, scope.case_id)}


@router.get("/integrations/geo/status", response_model=GeoStatusResponse,
            summary="Developer 3 geographic-search integration status (D2-02)")
def geo_status():
    provider = get_geo_provider()
    available, reason = provider.status()
    return {"available": available, "provider": provider.name, "reason": reason,
            "expected_contract": EXPECTED_CONTRACT}
