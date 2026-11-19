"""Advanced search endpoints (SEC-08, IPDR-10).

``POST /api/v1/search/flows``, ``/search/aaa-sessions``, ``/search/cdrs``.

* Permission ``data.read_masked`` (viewer, analyst, investigator, supervisor; never admin or auditor).
* Every search names an **open case**: the audit trail must say why the data was looked at.
* Results are **masked** unless the caller holds an active unmask grant for that case.
* Every search is appended to the audit ledger in the same transaction. The entry records the
  normalised filters, the page position, how many rows were returned, whether they were unmasked
  (with the grant id), and a SHA-256 over the returned row ids, so a disclosed result set can later
  be matched to the request that produced it.
* Server-side limits: time range ≤ ``SEARCH_MAX_DAYS``, page ≤ ``SEARCH_MAX_LIMIT``, statement
  timeout ``SEARCH_TIMEOUT_S`` (503 with advice to narrow the search).
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics import search as S
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import MaskingPolicy, policy_for
from app.ipdr.security.permissions import DATA_READ_MASKED

router = APIRouter(prefix="/api/v1/search", tags=["search"])


class _Common(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    time_from: datetime
    time_to: datetime
    operator: str | None = Field(default=None, max_length=32)
    order: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=100, ge=1)
    cursor: str | None = Field(default=None, max_length=512)
    with_total: bool = False


class FlowSearchRequest(_Common):
    subscriber_ip: str | None = Field(default=None, max_length=49)
    public_ip: str | None = Field(default=None, max_length=49)
    public_port: int | None = Field(default=None, ge=0, le=65535)
    dst_ip: str | None = Field(default=None, max_length=49)
    dst_port: int | None = Field(default=None, ge=0, le=65535)
    domain: str | None = Field(default=None, max_length=255)
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    imei: str | None = Field(default=None, max_length=16)
    protocol: int | str | None = None
    source_types: list[str] | None = Field(default=None, max_length=5)
    dst_country: str | None = Field(default=None, max_length=2)       # SEC-10 (GeoIP at query time)
    dst_region: str | None = Field(default=None, max_length=100)
    dst_city: str | None = Field(default=None, max_length=100)
    dst_asn: int | None = Field(default=None, ge=0, le=4294967295)
    flag: str | None = Field(default=None, max_length=32)               # SEC-D1: India-rule identity flag
    circle: str | None = Field(default=None, max_length=2)              # SEC-D1: subscriber-side circle
    include_overlapping: bool = False                                     # SEC-D2: flows started before the window


class AaaSearchRequest(_Common):
    framed_ip: str | None = Field(default=None, max_length=49)
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    imei: str | None = Field(default=None, max_length=16)
    flag: str | None = Field(default=None, max_length=32)


class CdrSearchRequest(_Common):
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    imei: str | None = Field(default=None, max_length=16)
    record_type: Literal["voice", "sms", "data"] | None = None
    flag: str | None = Field(default=None, max_length=32)
    circle: str | None = Field(default=None, max_length=2)


_COMMON = set(_Common.model_fields) - {"time_from", "time_to", "operator", "order"}


def _mask_flow(row: dict, policy: MaskingPolicy) -> dict:
    out = policy.apply(row)
    out["identity"] = policy.apply({k: v for k, v in row["identity"].items() if k != "aaa_session"})
    out["identity"]["aaa_session"] = row["identity"]["aaa_session"]
    return out


def _run(request: Request, p: Principal, body: _Common, kind: str, fn, spec) -> dict:
    s = request.app.state.settings
    if body.limit > s.SEARCH_MAX_LIMIT:
        raise HTTPException(422, f"limit must be 1-{s.SEARCH_MAX_LIMIT}")
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        S.set_timeout(conn, s.SEARCH_TIMEOUT_S)
        try:
            page = fn(conn, spec, limit=body.limit, cursor=body.cursor, with_total=body.with_total,
                      max_days=s.SEARCH_MAX_DAYS, max_limit=s.SEARCH_MAX_LIMIT)
        except S.SearchError as exc:
            raise HTTPException(422, str(exc)) from None
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":     # query_canceled (statement timeout)
                raise HTTPException(503, f"search exceeded {s.SEARCH_TIMEOUT_S} s; narrow the time range or add "
                                         "filters") from None
            raise
        S.set_timeout(conn, 0)
        id_key = "event_id" if kind == "flows" else "id"
        ids = [r[id_key] for r in page.rows]
        audit.append(conn, p.actor, f"search.{kind}", target_type="search", target_ref=page.query_sha256[:16],
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"filters": page.query, "query_sha256": page.query_sha256,
                              "page_cursor": body.cursor is not None, "limit": body.limit,
                              "returned": len(ids), "has_more": page.next_cursor is not None, "total": page.total,
                              "results_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(),
                              "unmasked": policy.unmasked,
                              "grant_id": str(policy.grant_id) if policy.grant_id else None})
    rows = [_mask_flow(r, policy) for r in page.rows] if kind == "flows" else [policy.apply(r) for r in page.rows]
    return {"case_ref": body.case_ref, "kind": kind, "masked": not policy.unmasked, "masking_reason": policy.reason,
            "query": page.query, "query_sha256": page.query_sha256, "returned": len(rows), "total": page.total,
            "next_cursor": page.next_cursor, "notes": page.notes, "results": rows}


@router.post("/flows")
def search_flows(body: FlowSearchRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    spec = S.FlowSearch(**body.model_dump(exclude=_COMMON))
    return _run(request, p, body, "flows", S.search_flows, spec)


@router.post("/aaa-sessions")
def search_aaa_sessions(body: AaaSearchRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    spec = S.AaaSearch(**body.model_dump(exclude=_COMMON))
    return _run(request, p, body, "aaa", S.search_aaa, spec)


@router.post("/cdrs")
def search_cdrs(body: CdrSearchRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    spec = S.CdrSearch(**body.model_dump(exclude=_COMMON))
    return _run(request, p, body, "cdr", S.search_cdr, spec)
