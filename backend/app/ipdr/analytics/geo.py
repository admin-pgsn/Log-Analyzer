"""Destination geolocation lookup (IPDR-08; ARCHITECTURE §6.5).

Part of the ``AnalyticsStore`` swap point (§14.4). Read-only.

* ``lookup``: one IP → country/region/city/lat-lon (city dataset) and ASN/organisation (ASN dataset).

The aggregate destination map (``map_data``, ``POST /geo/map``) was removed on 2026-11-11 (owner, E15): the map
screen shows one person's movement and traffic instead (``app.analytics.casefile.track``).

Every result names the dataset versions used and carries the approximation caveat.
"""
from __future__ import annotations

from sqlalchemy.engine import Connection

from app.ipdr.analytics.geodata import CAVEAT, GeoError, versions
from app.ipdr.analytics.geodata import lookup as _lookup
from app.ipdr.analytics.search import SearchError


def resolve_versions(conn: Connection, city_version_id: int | None, asn_version_id: int | None) -> dict:
    try:
        return versions(conn, city_version_id, asn_version_id)
    except GeoError as exc:
        raise SearchError(str(exc)) from None


def lookup(conn: Connection, ip: str, city_version_id: int | None = None, asn_version_id: int | None = None) -> dict:
    import ipaddress
    try:
        ip = str(ipaddress.ip_address((ip or "").strip()))
    except ValueError:
        raise SearchError(f"not an IP address: {ip!r}") from None
    vers = resolve_versions(conn, city_version_id, asn_version_id)
    if vers["city"] is None and vers["asn"] is None:
        raise SearchError("no GeoIP dataset loaded: load one with python -m app.geo load")
    return {"ip": ip, **_lookup(conn, ip, vers), "datasets": vers, "caveat": CAVEAT}

