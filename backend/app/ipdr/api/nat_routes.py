"""NAT/PAT resolution endpoints (SEC-07, IPDR-03).

Every request needs ``nat.resolve`` and an **open case** (each resolution is tied to an
investigation). Results are masked unless the caller holds an active unmask grant for that case
(``app.security.masking``). Each request is written to the audit ledger in the same transaction,
recording the query, the outcome, and whether identities were shown unmasked (with the grant id).
"""
from __future__ import annotations

import csv
import hashlib
import io
from dataclasses import asdict
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from app.ipdr.analytics.nat import MAX_TOLERANCE_S, Query as NatQuery
from app.ipdr.analytics.nat import ResolveError, resolve
from app.ipdr.api.deps import client_ip, require
from app.ipdr.api.deps import open_case as _open_case
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import MaskingPolicy, mask_ip, policy_for
from app.ipdr.security.permissions import NAT_RESOLVE

router = APIRouter(prefix="/api/v1/nat", tags=["nat"])
MAX_BATCH = 1000


class ResolveItem(BaseModel):
    public_ip: str = Field(min_length=2, max_length=45)
    port: int | None = Field(default=None, ge=0, le=65535)
    timestamp: datetime
    tolerance_s: float | None = Field(default=None, ge=0, le=MAX_TOLERANCE_S)
    protocol: int | None = Field(default=None, ge=0, le=255)
    operator: str | None = Field(default=None, max_length=32)


class ResolveRequest(ResolveItem):
    case_ref: str = Field(min_length=3, max_length=128)


class BatchRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    items: list[ResolveItem] = Field(min_length=1, max_length=MAX_BATCH)


def _render(res, policy: MaskingPolicy) -> dict:
    out = []
    for c in res.candidates:
        d = asdict(c)
        d["subscriber"] = policy.apply(d["subscriber"])
        if not policy.unmasked:
            d["nat"]["private_ip"] = mask_ip(d["nat"]["private_ip"])
        out.append(d)
    return {"query": res.query, "status": res.status, "subscriber_count": res.subscriber_count,
            "explanation": res.explanation, "candidates": out}


def _iso(v):
    return v.isoformat() if isinstance(v, datetime) else v


def _item_query(item: ResolveItem) -> NatQuery:
    return NatQuery(item.public_ip, item.port, item.timestamp, item.tolerance_s, item.protocol, item.operator)


def _resolve_many(request: Request, p: Principal, case_ref: str, items: list, input_sha256: str, source: str) -> dict:
    s = request.app.state.settings
    results, summary = [], {"unique": 0, "ambiguous": 0, "none": 0, "error": 0}
    with request.app.state.engine.begin() as conn:
        _open_case(conn, case_ref, p)
        policy = policy_for(conn, p, case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        for i, item in enumerate(items):
            if isinstance(item, str):                     # a CSV row that failed to parse
                results.append({"index": i, "error": item})
                summary["error"] += 1
                continue
            try:
                res = resolve(conn, _item_query(item))
            except ResolveError as exc:
                results.append({"index": i, "error": str(exc)})
                summary["error"] += 1
                continue
            summary[res.status] += 1
            results.append({"index": i, **_render(res, policy)})
        audit.append(conn, p.actor, "nat.resolve_batch", target_type="nat_batch", target_ref=input_sha256[:16],
                     case_ref=case_ref, client_ip=client_ip(request),
                     details={"source": source, "items": len(items), "input_sha256": input_sha256, "summary": summary,
                              "unmasked": policy.unmasked, "grant_id": str(policy.grant_id) if policy.grant_id else None,
                              "queries": [[r.get("query", {}).get("public_ip"), r.get("query", {}).get("port"),
                                           _iso(r.get("query", {}).get("timestamp")), r.get("status", "error")]
                                          for r in results]})
    return {"case_ref": case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason,
            "summary": summary, "results": results}


@router.post("/resolve")
def resolve_one(body: ResolveRequest, request: Request, p: Principal = Depends(require(NAT_RESOLVE))):
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        _open_case(conn, body.case_ref, p)
        try:
            res = resolve(conn, _item_query(body))
        except ResolveError as exc:
            raise HTTPException(422, str(exc)) from None
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        audit.append(conn, p.actor, "nat.resolve", target_type="public_ip",
                     target_ref=f"{res.query['public_ip']}:{body.port if body.port is not None else '*'}",
                     case_ref=body.case_ref, client_ip=client_ip(request),
                     details={"timestamp": _iso(res.query["timestamp"]), "tolerance_s": str(res.query["tolerance_s"]),
                              "status": res.status, "candidates": len(res.candidates),
                              "subscriber_count": res.subscriber_count, "unmasked": policy.unmasked,
                              "grant_id": str(policy.grant_id) if policy.grant_id else None,
                              "cited_nat_rows": [c.nat["id"] for c in res.candidates]})
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason,
            **_render(res, policy)}


@router.post("/resolve/batch")
def resolve_batch(body: BatchRequest, request: Request, p: Principal = Depends(require(NAT_RESOLVE))):
    digest = hashlib.sha256(body.model_dump_json(include={"items"}).encode()).hexdigest()
    return _resolve_many(request, p, body.case_ref, body.items, digest, "json")


@router.post("/resolve/batch-csv")
async def resolve_batch_csv(request: Request, case_ref: str = Query(min_length=3, max_length=128),
                            p: Principal = Depends(require(NAT_RESOLVE))):
    """Body: CSV with header ``public_ip,port,timestamp[,tolerance_s]`` (e.g. a court-order list).
    Blank port = unknown. Rows that cannot be parsed are reported per row; the rest are resolved."""
    raw = await request.body()
    if len(raw) > 2_000_000:
        raise HTTPException(413, "CSV body larger than 2 MB")
    try:
        content = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise HTTPException(422, "CSV must be UTF-8") from None
    reader = csv.DictReader(io.StringIO(content))
    if not reader.fieldnames or not {"public_ip", "port", "timestamp"} <= {f.strip() for f in reader.fieldnames}:
        raise HTTPException(422, "CSV header must contain public_ip,port,timestamp")
    items: list = []
    for row in reader:
        row = {(k or "").strip(): (v or "").strip() for k, v in row.items()}
        try:
            items.append(ResolveItem(public_ip=row["public_ip"], port=int(row["port"]) if row["port"] else None,
                                     timestamp=datetime.fromisoformat(row["timestamp"].replace("Z", "+00:00")),
                                     tolerance_s=float(row["tolerance_s"]) if row.get("tolerance_s") else None))
        except (ValueError, KeyError) as exc:
            items.append(f"unparseable row: {type(exc).__name__}")
        if len(items) > MAX_BATCH:
            raise HTTPException(413, f"at most {MAX_BATCH} rows per batch")
    if not items:
        raise HTTPException(422, "CSV has no data rows")
    return _resolve_many(request, p, case_ref, items, hashlib.sha256(raw).hexdigest(), "csv")
