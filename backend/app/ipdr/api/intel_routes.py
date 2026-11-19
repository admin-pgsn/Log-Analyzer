"""Threat-intelligence endpoints (SEC-09, IPDR-05/06).

* ``GET  /api/v1/intel/feeds``: feed snapshots (no subscriber data).
* ``POST /api/v1/intel/reputation``: reputation of an IP or domain (no subscriber data; audited,
  because the looked-up value reveals investigative interest).
* ``POST /api/v1/intel/matches``, ``/intel/exposure``: indicator hits on subscriber traffic: open
  case, masked unless an unmask grant is active, audited (same pattern as search).

* ``POST /api/v1/intel/alerts`` (SEC-23): hits by detection time, one row per indicator × subscriber; open case,
  masked, audited.
* Analyst watchlists (``/intel/watchlists``) were removed on 2026-11-11 (owner, E16).

All others need ``data.read_masked``.
"""
from __future__ import annotations

import hashlib
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics import intel as I
from app.ipdr.analytics.search import SearchError, set_timeout
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import policy_for
from app.ipdr.security.permissions import DATA_READ_MASKED

router = APIRouter(prefix="/api/v1/intel", tags=["intel"])


class ReputationRequest(BaseModel):
    value: str = Field(min_length=2, max_length=253)
    at: datetime | None = None


class MatchFilters(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    time_from: datetime
    time_to: datetime
    operator: str | None = Field(default=None, max_length=32)
    categories: list[str] | None = Field(default=None, max_length=8)
    feeds: list[str] | None = Field(default=None, max_length=20)
    min_score: int | None = Field(default=None, ge=0, le=100)
    known_at_time_only: bool = False
    dst_ip: str | None = Field(default=None, max_length=49)
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    order: Literal["asc", "desc"] = "asc"


class MatchesRequest(MatchFilters):
    limit: int = Field(default=100, ge=1)
    cursor: str | None = Field(default=None, max_length=512)
    with_total: bool = False


class ExposureRequest(MatchFilters):
    limit: int = Field(default=100, ge=1, le=1000)


_FILTER_FIELDS = set(MatchFilters.model_fields) - {"case_ref"}


class AlertsRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    detected_from: datetime
    detected_to: datetime
    categories: list[str] | None = Field(default=None, max_length=8)
    feeds: list[str] | None = Field(default=None, max_length=20)
    min_score: int | None = Field(default=None, ge=0, le=100)
    limit: int = Field(default=200, ge=1, le=1000)


@router.get("/feeds")
def feeds(request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    with request.app.state.engine.connect() as conn:
        rows = conn.execute(text(
            "SELECT s.id, s.feed, s.version_label, s.source_url, s.sha256, s.retrieved_at, s.loaded_at, s.indicator_count, "
            "(SELECT count(*) FROM ti_indicator i WHERE i.snapshot_id = s.id AND i.valid_to IS NULL) AS active_indicators "
            "FROM ti_feed_snapshot s ORDER BY s.feed, s.retrieved_at DESC")).all()
    return [{**dict(r._mapping), "retrieved_at": I._iso(r.retrieved_at), "loaded_at": I._iso(r.loaded_at),
             "current": r.active_indicators > 0} for r in rows]


@router.post("/reputation")
def reputation(body: ReputationRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    with request.app.state.engine.begin() as conn:
        try:
            out = I.reputation(conn, body.value, body.at)
        except SearchError as exc:
            raise HTTPException(422, str(exc)) from None
        audit.append(conn, p.actor, "intel.reputation", target_type=out["value_type"], target_ref=out["value"],
                     client_ip=client_ip(request),
                     details={"score": out["score"], "level": out["level"], "categories": out["categories"],
                              "at": out.get("at")})
    return out


def _guarded(request: Request, conn, fn):
    s = request.app.state.settings
    set_timeout(conn, s.SEARCH_TIMEOUT_S)
    try:
        return fn()
    except SearchError as exc:
        raise HTTPException(422, str(exc)) from None
    except OperationalError as exc:
        if getattr(exc.orig, "sqlstate", None) == "57014":
            raise HTTPException(503, f"query exceeded {s.SEARCH_TIMEOUT_S} s; narrow the time range") from None
        raise


@router.post("/matches")
def matches(body: MatchesRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    s = request.app.state.settings
    if body.limit > s.SEARCH_MAX_LIMIT:
        raise HTTPException(422, f"limit must be 1-{s.SEARCH_MAX_LIMIT}")
    spec = I.MatchSearch(**body.model_dump(include=_FILTER_FIELDS))
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        page = _guarded(request, conn, lambda: I.search_matches(
            conn, spec, limit=body.limit, cursor=body.cursor, with_total=body.with_total,
            max_days=s.SEARCH_MAX_DAYS, max_limit=s.SEARCH_MAX_LIMIT))
        set_timeout(conn, 0)
        ids = [str(r["match_id"]) for r in page.rows]
        audit.append(conn, p.actor, "intel.matches", target_type="search", target_ref=page.query_sha256[:16],
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"filters": page.query, "query_sha256": page.query_sha256,
                              "page_cursor": body.cursor is not None, "returned": len(ids),
                              "has_more": page.next_cursor is not None, "total": page.total,
                              "results_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(),
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None})
    rows = []
    for r in page.rows:
        r = dict(r)
        r["flow"] = policy.apply(r["flow"])
        r["identity"] = policy.apply(r["identity"])
        rows.append(r)
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason,
            "query": page.query, "query_sha256": page.query_sha256, "returned": len(rows), "total": page.total,
            "next_cursor": page.next_cursor, "results": rows}


@router.post("/exposure")
def exposure(body: ExposureRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    s = request.app.state.settings
    spec = I.MatchSearch(**body.model_dump(include=_FILTER_FIELDS))
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        out = _guarded(request, conn, lambda: I.exposure(conn, spec, max_days=s.SEARCH_MAX_DAYS, limit=body.limit))
        set_timeout(conn, 0)
        audit.append(conn, p.actor, "intel.exposure", target_type="search", target_ref=out["query_sha256"][:16],
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"filters": out["query"], "query_sha256": out["query_sha256"],
                              "subjects": out["subject_count"],
                              "results_sha256": hashlib.sha256("\n".join(
                                  f"{x['msisdn']}|{x['imsi']}|{x['subscriber_ip']}" for x in out["subjects"]).encode()
                              ).hexdigest(),
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None})
    out["subjects"] = [policy.apply(x) for x in out["subjects"]]
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason, **out}


@router.post("/alerts")
def alerts(body: AlertsRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    s = request.app.state.settings
    spec = I.AlertSearch(**body.model_dump(exclude={"case_ref", "limit"}))
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        out = _guarded(request, conn, lambda: I.alerts(conn, spec, max_days=s.SEARCH_MAX_DAYS, limit=body.limit))
        set_timeout(conn, 0)
        audit.append(conn, p.actor, "intel.alerts", target_type="search", target_ref=out["query_sha256"][:16],
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"filters": out["query"], "query_sha256": out["query_sha256"], "returned": out["returned"],
                              "results_sha256": hashlib.sha256("\n".join(
                                  f"{a['indicator']}|{a['msisdn']}|{a['imsi']}|{a['subscriber_ip']}" for a in out["alerts"]
                              ).encode()).hexdigest(),
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None})
    out["alerts"] = [policy.apply(a) for a in out["alerts"]]
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason, **out}
