"""Geolocation endpoints (SEC-10, IPDR-08).

* ``GET  /api/v1/geo/versions``: loaded GeoIP/ASN dataset versions.
* ``POST /api/v1/geo/lookup``: one destination IP (no subscriber data, so nothing to mask; audited). Optional
  ``case_ref`` (final round, the map screen's *Look up IP* box sends it): must be an open case and is recorded in
  the audit entry.
* ``POST /api/v1/geo/map`` (destination aggregates) was removed on 2026-11-11 (owner, E15) with the map's
  Destinations view; one person's movement and traffic is ``POST /api/v1/subscribers/track``.

All need ``data.read_masked``.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.ipdr.analytics import geo as G
from app.ipdr.analytics.search import SearchError, _iso
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.permissions import DATA_READ_MASKED

router = APIRouter(prefix="/api/v1/geo", tags=["geo"])


class LookupRequest(BaseModel):
    ip: str = Field(min_length=2, max_length=45)
    case_ref: str | None = Field(default=None, min_length=1, max_length=64)
    city_version_id: int | None = None
    asn_version_id: int | None = None


@router.get("/versions")
def geo_versions(request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    with request.app.state.engine.connect() as conn:
        rows = conn.execute(text("SELECT id, source, version_label, sha256, record_count, is_active, loaded_at "
                                 "FROM geoip_version ORDER BY source, loaded_at DESC")).all()
    return [{**dict(r._mapping), "kind": r.source.rsplit("_", 1)[-1], "loaded_at": _iso(r.loaded_at)} for r in rows]


@router.post("/lookup")
def geo_lookup(body: LookupRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    with request.app.state.engine.begin() as conn:
        if body.case_ref is not None:
            open_case(conn, body.case_ref, p)
        try:
            out = G.lookup(conn, body.ip, body.city_version_id, body.asn_version_id)
        except SearchError as exc:
            raise HTTPException(422, str(exc)) from None
        audit.append(conn, p.actor, "geo.lookup", target_type="ip", target_ref=out["ip"], case_ref=body.case_ref,
                     client_ip=client_ip(request),
                     details={"country": out["country"], "asn": out["asn"],
                              "city_version_id": out["datasets"]["city"]["id"] if out["datasets"]["city"] else None,
                              "asn_version_id": out["datasets"]["asn"]["id"] if out["datasets"]["asn"] else None})
    return out

