"""GeoIP version resolution and lookup SQL shared by search, map and lookup (SEC-10).

Lookups run at **query time** against a chosen dataset version (default: the active one per kind).
Flow records are append-only evidence, so they are not rewritten with geo columns; instead every
result names the dataset version (id, source, label, SHA-256) that produced it, and a version can be
pinned to reproduce an earlier answer. Ranges within one version never overlap (loader rule), so
the containing range is the answer.
"""
from __future__ import annotations

from sqlalchemy import text
from sqlalchemy.engine import Connection

CAVEAT = ("IP geolocation is approximate: it shows where an address is registered or hosted (often a "
          "data centre or CDN), not where a person is; city level is unreliable.")


class GeoError(ValueError):
    pass


def versions(conn: Connection, city_version_id: int | None = None, asn_version_id: int | None = None) -> dict:
    """{"city": {...}|None, "asn": {...}|None}; pinned ids must exist and be of the right kind."""
    out = {}
    for kind, pinned in (("city", city_version_id), ("asn", asn_version_id)):
        if pinned is not None:
            r = conn.execute(text("SELECT id, source, version_label, sha256, is_active FROM geoip_version WHERE id = :i"),
                             {"i": pinned}).first()
            if r is None or not r.source.endswith("_" + kind):
                raise GeoError(f"{kind}_version_id {pinned} is not a {kind} GeoIP dataset version")
        else:
            r = conn.execute(text("SELECT id, source, version_label, sha256, is_active FROM geoip_version "
                                  "WHERE is_active AND source LIKE :p ORDER BY id DESC LIMIT 1"),
                             {"p": f"%\\_{kind}"}).first()
        out[kind] = None if r is None else {"id": r.id, "source": r.source, "version_label": r.version_label,
                                            "sha256": r.sha256, "active": r.is_active}
    return out


def lateral_sql(ip_expr: str) -> str:
    """LEFT JOIN LATERALs ``gc`` (city) and ``ga`` (ASN) for ``ip_expr``; params ``gcv``/``gav`` (may be NULL)."""
    return f"""
  LEFT JOIN LATERAL (SELECT g.country_code, g.region, g.city, g.latitude, g.longitude FROM geoip_range g
                      WHERE g.version_id = CAST(:gcv AS int) AND g.network >>= {ip_expr} LIMIT 1) gc ON true
  LEFT JOIN LATERAL (SELECT g.asn, g.as_org FROM geoip_range g
                      WHERE g.version_id = CAST(:gav AS int) AND g.network >>= {ip_expr} LIMIT 1) ga ON true"""


GEO_COLUMNS = ("gc.country_code AS geo_country, gc.region AS geo_region, gc.city AS geo_city, "
               "gc.latitude AS geo_lat, gc.longitude AS geo_lon, ga.asn AS geo_asn, ga.as_org AS geo_as_org")


def geo_of(r: dict) -> dict:
    return {"country": r["geo_country"], "region": r["geo_region"], "city": r["geo_city"],
            "latitude": r["geo_lat"], "longitude": r["geo_lon"], "asn": r["geo_asn"], "as_org": r["geo_as_org"]}


def exists_clause(kind: str, cond: str, ip_expr: str = "f.dst_ip") -> str:
    v = "gcv" if kind == "city" else "gav"
    return (f"EXISTS (SELECT 1 FROM geoip_range g WHERE g.version_id = CAST(:{v} AS int) "
            f"AND g.network >>= {ip_expr} AND {cond})")


def lookup(conn: Connection, ip: str, vers: dict) -> dict:
    r = conn.execute(text(f"SELECT {GEO_COLUMNS} FROM (SELECT CAST(:ip AS inet) AS ip) x {lateral_sql('x.ip')}"),
                     {"ip": ip, "gcv": vers["city"]["id"] if vers["city"] else None,
                      "gav": vers["asn"]["id"] if vers["asn"] else None}).one()
    return geo_of(dict(r._mapping))
