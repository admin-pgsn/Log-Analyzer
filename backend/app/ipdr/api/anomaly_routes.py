"""Anomaly detection endpoints (SEC-12, IPDR-09).

* ``POST /api/v1/anomalies/run``: start a detection run (``data.analyse``; audited). Returns counts only.
* ``GET  /api/v1/anomalies/runs``: list runs.
* ``POST /api/v1/anomalies/search``: detections in a time range (open case, masked unless an unmask
  grant is active, audited). Ordered by score, then id (newest first).
* ``POST /api/v1/anomalies/{id}/triage``: acknowledge / dismiss / escalate with a note (open case, audited).
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import json
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.ipdr.analytics.anomaly import DETECTORS, MODEL_VERSION
from app.ipdr.analytics.search import SearchError, _identity, _ip_or_net, _iso, _time_range
from app.ipdr.anomaly.service import TRIAGE_STATES, run_detection, triage
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import policy_for
from app.ipdr.security.permissions import DATA_ANALYSE

router = APIRouter(prefix="/api/v1/anomalies", tags=["anomalies"])
DetectorName = Literal["volume_spike", "exfil_ratio", "fan_out", "new_country", "new_asn", "night_shift", "beaconing",
                       "tor_vpn_onset"]


class RunRequest(BaseModel):
    time_from: datetime
    time_to: datetime
    detectors: list[DetectorName] | None = Field(default=None, max_length=8)


class SearchRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    time_from: datetime
    time_to: datetime
    detectors: list[DetectorName] | None = Field(default=None, max_length=8)
    statuses: list[Literal["new", "acknowledged", "dismissed", "escalated"]] | None = Field(default=None, max_length=4)
    min_score: float | None = Field(default=None, ge=0, le=100)
    msisdn: str | None = Field(default=None, max_length=24)
    imsi: str | None = Field(default=None, max_length=15)
    subscriber_ip: str | None = Field(default=None, max_length=45)
    model_version: str | None = Field(default=None, max_length=32)
    limit: int = Field(default=100, ge=1)
    cursor: str | None = Field(default=None, max_length=512)


class TriageRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    status: Literal["acknowledged", "dismissed", "escalated"]
    note: str | None = Field(default=None, max_length=2000)


@router.post("/run")
def start_run(body: RunRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    s = request.app.state.settings
    try:
        r = run_detection(request.app.state.engine, body.time_from, body.time_to, detectors=body.detectors,
                          actor=p.actor, max_days=s.SEARCH_MAX_DAYS)
    except SearchError as exc:
        raise HTTPException(422, str(exc)) from None
    return {"run_id": r.run_id, "model_version": r.model_version, "rows_analysed": r.rows_analysed,
            "detections": r.detections, "inserted": r.inserted, "by_detector": r.by_detector,
            "geo_available": r.geo_available}


@router.get("/runs")
def list_runs(request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    with request.app.state.engine.connect() as conn:
        rows = conn.execute(text("SELECT id, model_version, time_from, time_to, detectors, parameters, started_by, "
                                 "started_at, finished_at, detections, inserted FROM anomaly_run ORDER BY id DESC")).all()
    return [{**dict(r._mapping), **{k: _iso(getattr(r, k)) for k in ("time_from", "time_to", "started_at", "finished_at")}}
            for r in rows]


def _cursor(qhash: str, score: float, aid: int) -> str:
    return base64.urlsafe_b64encode(json.dumps({"q": qhash[:16], "s": score, "i": aid}).encode()).decode().rstrip("=")


def _uncursor(c: str, qhash: str) -> tuple[float, int]:
    try:
        d = json.loads(base64.urlsafe_b64decode(c + "=" * (-len(c) % 4)))
        score, aid, q = float(d["s"]), int(d["i"]), d["q"]
    except (ValueError, KeyError, TypeError, binascii.Error):
        raise HTTPException(422, "cursor is not valid") from None
    if q != qhash[:16]:
        raise HTTPException(422, "cursor belongs to a different query; repeat the search without a cursor")
    return score, aid


@router.post("/search")
def search(body: SearchRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    s = request.app.state.settings
    if body.limit > s.SEARCH_MAX_LIMIT:
        raise HTTPException(422, f"limit must be 1-{s.SEARCH_MAX_LIMIT}")
    try:
        lo, hi = _time_range(body.time_from, body.time_to, s.SEARCH_MAX_DAYS)
        subj = [(k, v) for k, v in (("msisdn", _identity("msisdn", body.msisdn)), ("imsi", _identity("imsi", body.imsi)),
                                    ("subscriber_ip", (_ip_or_net(body.subscriber_ip, "subscriber_ip") or (None,))[0]))
                if v]
    except SearchError as exc:
        raise HTTPException(422, str(exc)) from None
    if len(subj) > 1:
        raise HTTPException(422, "give at most one of msisdn, imsi, subscriber_ip")
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "detectors": sorted(body.detectors or []) or None,
         "statuses": sorted(body.statuses or []) or None,
         "min_score": None if body.min_score is None else str(body.min_score),   # audit details allow no floats
         "subject": list(subj[0]) if subj else None, "model_version": body.model_version}
    qhash = hashlib.sha256(json.dumps(q, sort_keys=True).encode()).hexdigest()
    where = ["a.window_start < :hi", "a.window_end > :lo"]
    params: dict = {"lo": lo, "hi": hi, "n": body.limit + 1}
    if q["detectors"]:
        where.append("a.detector = ANY(:dets)")
        params["dets"] = q["detectors"]
    if q["statuses"]:
        where.append("a.status = ANY(:sts)")
        params["sts"] = q["statuses"]
    if body.min_score is not None:
        where.append("a.score >= :ms")
        params["ms"] = body.min_score
    if subj:
        where.append("a.subject_type = :st AND a.subject_value = :sv")
        params.update(st=subj[0][0], sv=subj[0][1])
    if body.model_version:
        where.append("a.model_version = :mv")
        params["mv"] = body.model_version
    if body.cursor:
        params["cs"], params["ci"] = _uncursor(body.cursor, qhash)
        where.append("(a.score, a.id) < (:cs, :ci)")
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        rows = conn.execute(text(
            "SELECT a.*, o.code AS operator, u.username AS triaged_by_username FROM anomaly a "
            "LEFT JOIN operators o ON o.id = a.operator_id LEFT JOIN app_user u ON u.id = a.triaged_by "
            f"WHERE {' AND '.join(where)} ORDER BY a.score DESC, a.id DESC LIMIT :n"), params).all()
        has_more = len(rows) > body.limit
        rows = rows[:body.limit]
        out = [{"id": r.id, "detector": r.detector, "model_version": r.model_version, "subject_type": r.subject_type,
                r.subject_type: r.subject_value, "operator": r.operator, "window_start": _iso(r.window_start),
                "window_end": _iso(r.window_end), "feature": r.feature, "observed": r.observed,
                "baseline_median": r.baseline_median, "baseline_mad": r.baseline_mad, "robust_z": r.robust_z,
                "score": r.score, "explanation": r.explanation, "details": r.details, "status": r.status,
                "detected_at": _iso(r.detected_at), "run_id": r.run_id, "triaged_by": r.triaged_by_username,
                "triaged_at": _iso(r.triaged_at), "triage_note": r.triage_note} for r in rows]
        ids = [str(x["id"]) for x in out]
        audit.append(conn, p.actor, "anomaly.search", target_type="search", target_ref=qhash[:16], case_ref=body.case_ref,
                     client_ip=client_ip(request),
                     details={"filters": q, "returned": len(ids), "has_more": has_more,
                              "results_sha256": hashlib.sha256("\n".join(ids).encode()).hexdigest(),
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None})
    nxt = _cursor(qhash, rows[-1].score, rows[-1].id) if has_more else None
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason, "query": q,
            "returned": len(out), "next_cursor": nxt, "results": [policy.apply(x) for x in out]}


@router.post("/{anomaly_id}/triage")
def triage_anomaly(anomaly_id: int, body: TriageRequest, request: Request, p: Principal = Depends(require(DATA_ANALYSE))):
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        try:
            old, new = triage(conn, anomaly_id, body.status, body.note, p.user_id)
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None
        except SearchError as exc:
            raise HTTPException(409 if "already" in str(exc) else 422, str(exc)) from None
        audit.append(conn, p.actor, "anomaly.triage", target_type="anomaly", target_ref=str(anomaly_id),
                     case_ref=body.case_ref, client_ip=client_ip(request), justification=body.note,
                     details={"from": old, "to": new})
    return {"id": anomaly_id, "status": new, "previous_status": old}
