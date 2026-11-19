"""Subscriber 360, timeline and CDR↔IPDR correlation endpoints (SEC-11, IPDR-04, IPDR-07).

All require ``data.analyse`` (analyst, investigator, supervisor) and an **open case**: these views are
identity-revealing by nature (ARCHITECTURE §7.2). Results are masked unless the caller holds an
active unmask grant for the case, and every request is audited with the filters, counts and a
SHA-256 of the returned content.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics import casefile as CF
from app.ipdr.analytics import subscriber as SUB
from app.ipdr.analytics.search import SearchError, set_timeout
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import MaskingPolicy, policy_for
from app.ipdr.security.permissions import DATA_ANALYSE

router = APIRouter(prefix="/api/v1/subscribers", tags=["subscribers"])


class SubjectRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    time_from: datetime
    time_to: datetime
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    imei: str | None = Field(default=None, max_length=15)
    operator: str | None = Field(default=None, max_length=32)


class ProfileRequest(SubjectRequest):
    top_n: int = Field(default=10, ge=1, le=50)


class TimelineRequest(SubjectRequest):
    kinds: list[Literal["aaa_session", "nat_allocation", "cdr", "flow"]] | None = Field(default=None, max_length=4)
    order: Literal["asc", "desc"] = "asc"
    limit: int = Field(default=200, ge=1)
    cursor: str | None = Field(default=None, max_length=512)
    with_counts: bool = False


class WebHistoryRequest(SubjectRequest):
    limit: int = Field(default=1000, ge=1, le=5000)


class TrackRequest(SubjectRequest):
    # all connections of one person in the window (map); its own cap, not the search page size SEARCH_MAX_LIMIT
    max_flows: int = Field(default=5000, ge=1, le=5000)


class CorrelationRequest(SubjectRequest):
    window_s: int = Field(default=60, ge=0, le=900)
    limit: int = Field(default=500, ge=1)
    cursor: str | None = Field(default=None, max_length=512)


def _subject(body: SubjectRequest) -> SUB.Subject:
    return SUB.Subject(body.time_from, body.time_to, body.msisdn, body.imsi, body.imei, body.operator)


def _masked_list(items, policy: MaskingPolicy) -> list:
    return [policy.apply(x) for x in items]


def _run(request: Request, p: Principal, body: SubjectRequest, action: str, fn, mask):
    s = request.app.state.settings
    if getattr(body, "limit", 0) > s.SEARCH_MAX_LIMIT:
        raise HTTPException(422, f"limit must be 1-{s.SEARCH_MAX_LIMIT}")
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        set_timeout(conn, s.SEARCH_TIMEOUT_S)
        try:
            out = fn(conn, s)
        except SearchError as exc:
            raise HTTPException(422, str(exc)) from None
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":
                raise HTTPException(503, f"query exceeded {s.SEARCH_TIMEOUT_S} s; narrow the time range") from None
            raise
        set_timeout(conn, 0)
        digest = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()
        audit.append(conn, p.actor, action, target_type="subscriber", target_ref=out["query_sha256"][:16],
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"filters": out["query"], "query_sha256": out["query_sha256"],
                              "summary": _summary(action, out), "results_sha256": digest,
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None})
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason, **mask(out, policy)}


def _summary(action: str, out: dict) -> dict:
    if action == "subscriber.360":
        return {"identities": len(out["identities"]), "changes": len(out["changes"]), "aaa_sessions": out["aaa"]["sessions"],
                "flows": out["data"]["flows"], "cdr_events": out["cdr"]["events"]}
    if action == "subscriber.timeline":
        return {"returned": out["returned"], "has_more": out["next_cursor"] is not None, "counts": out["counts"]}
    if action == "subscriber.locations":
        return {"observations": out["observations"], "stays": len(out["stays"]), "cities": len(out["cities"])}
    if action == "subscriber.track":
        return {"total": out["total"], "returned": out["returned"], "located": out["located"],
                "stays": len(out["stays"]), "cities": len(out["cities"]), "categories": out["categories"]}
    if action == "subscriber.web_history":
        return {"total": out["total"], "returned": out["returned"], "sites": len(out["sites"]),
                "tor_sessions": out["tor_sessions"], "artefacts": len(out["artefacts"])}
    return {"returned": out["returned"], "has_more": out["next_cursor"] is not None,
            "events": out["summary"]["events"], "without_data_session": out["summary"]["without_data_session"]}


def _mask_profile(out: dict, policy: MaskingPolicy) -> dict:
    out["identities"] = _masked_list(out["identities"], policy)
    for c in out["changes"]:
        c["old"], c["new"] = policy.apply(c["old"]), policy.apply(c["new"])
    out["aaa"]["framed_ips"] = _masked_list(out["aaa"]["framed_ips"], policy)
    out["cdr"]["contacts"] = _masked_list(out["cdr"]["contacts"], policy)
    out["kyc"] = _masked_list(out.get("kyc", []), policy)
    return out


def _mask_web(out: dict, policy: MaskingPolicy) -> dict:
    out["artefacts"] = _masked_list(out["artefacts"], policy)
    out["artefact_imeis"] = [policy.apply({"imei": i})["imei"] for i in out["artefact_imeis"]]
    return out


def _profile(conn, body: "ProfileRequest", s) -> dict:
    out = SUB.profile_360(conn, _subject(body), top_n=body.top_n, max_days=s.SEARCH_MAX_DAYS)
    out["kyc"] = CF.kyc(conn, _subject(body), max_days=s.SEARCH_MAX_DAYS)["records"]   # subscriber details (0019)
    return out


def _mask_timeline(out: dict, policy: MaskingPolicy) -> dict:
    out["events"] = _masked_list(out["events"], policy)
    return out


def _mask_correlation(out: dict, policy: MaskingPolicy) -> dict:
    for e in out["events"]:
        e["cdr"] = policy.apply(e["cdr"])
        if e["data_session"]:
            e["data_session"] = policy.apply(e["data_session"])
    return out


@router.post("/360")
def subscriber_360(body: ProfileRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    return _run(request, p, body, "subscriber.360", lambda conn, s: _profile(conn, body, s), _mask_profile)


@router.post("/locations")
def subscriber_locations(body: SubjectRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    """Location history from serving cells (cell reference of the case workbook); never a GPS position."""
    return _run(request, p, body, "subscriber.locations",
                lambda conn, s: CF.locations(conn, _subject(body), max_days=s.SEARCH_MAX_DAYS), lambda out, policy: out)


@router.post("/track")
def subscriber_track(body: TrackRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    """E14 (IPDR-08, IPDR-07): movement and traffic for the map: serving-cell stays and every connection from the
    serving cell of that time to the GeoIP location of its destination. Same rules as the other subscriber views."""
    return _run(request, p, body, "subscriber.track",
                lambda conn, s: CF.track(conn, _subject(body), limit=body.max_flows, max_days=s.SEARCH_MAX_DAYS),
                lambda out, policy: out)


@router.post("/web-history")
def subscriber_web_history(body: WebHistoryRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    """Sites visited (domain level) and threat-listed destinations in time order, plus seized-device artefacts."""
    return _run(request, p, body, "subscriber.web_history",
                lambda conn, s: CF.web_history(conn, _subject(body), limit=body.limit, max_days=s.SEARCH_MAX_DAYS),
                _mask_web)


@router.post("/timeline")
def subscriber_timeline(body: TimelineRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    return _run(request, p, body, "subscriber.timeline",
                lambda conn, s: SUB.timeline(conn, _subject(body), kinds=body.kinds, order=body.order, limit=body.limit,
                                             cursor=body.cursor, with_counts=body.with_counts,
                                             max_days=s.SEARCH_MAX_DAYS, max_limit=s.SEARCH_MAX_LIMIT),
                _mask_timeline)


@router.post("/correlation")
def subscriber_correlation(body: CorrelationRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    return _run(request, p, body, "subscriber.correlation",
                lambda conn, s: SUB.correlate(conn, _subject(body), window_s=body.window_s, limit=body.limit,
                                              cursor=body.cursor, max_days=s.SEARCH_MAX_DAYS,
                                              max_limit=s.SEARCH_MAX_LIMIT),
                _mask_correlation)
