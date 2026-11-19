"""Load GeoIP / ASN datasets as versions (IPDR-08; ARCHITECTURE §6.5).

Input: the **DB-IP Lite CSV layout** (also produced by ``tools.geogen``), UTF-8, header optional, plain or
gzip-compressed (the ``.csv.gz`` files DB-IP publishes; SEC-24). MaxMind GeoLite2 CSV files are converted to this
layout by ``app.geo.geolite2`` first:

* city dataset (source name ending ``_city``): ``ip_start,ip_end,continent,country,stateprov,city,latitude,longitude``
* ASN dataset (source name ending ``_asn``):   ``ip_start,ip_end,as_number,as_organization``

Each start–end range is converted to the minimal list of CIDR networks (``geoip_range.network``).
Validation is strict and rejects the whole file on any error: addresses of one family with
start ≤ end, ranges sorted and **non-overlapping** (so every address has at most one answer per
dataset), ISO country code (``ZZ`` = unknown → NULL), latitude/longitude in range, AS number in
0–4294967295.

Versioning: each load is a ``geoip_version`` with the file SHA-256; the same file again for the
same source is a no-op. A loaded version becomes **active** (``activate=True``) and replaces the
previously active version of the same kind (at most one active city and one active ASN dataset).
Older versions stay in the database so earlier results can be reproduced by pinning a version.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import ipaddress
import re
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import Engine, text

from app.ipdr.security import audit
from app.ipdr.security.audit import SYSTEM, Actor

SOURCE_RE = re.compile(r"^[a-z0-9_]{2,59}_(city|asn)$")
COUNTRY_RE = re.compile(r"^[A-Z]{2}$")
MAX_BYTES = 1_500_000_000


class GeoLoadError(ValueError):
    pass


@dataclass
class GeoLoadResult:
    version_id: int
    source: str
    kind: str
    version_label: str
    sha256: str
    ranges: int
    networks: int
    active: bool
    already_loaded: bool = False
    deactivated: list[int] | None = None


def kind_of(source: str) -> str:
    m = SOURCE_RE.fullmatch(source or "")
    if not m:
        raise GeoLoadError("source must match ^[a-z0-9_]{2,59}_(city|asn)$, e.g. synthetic_city, dbip_lite_asn")
    return m.group(1)


def _float(v: str, lo: float, hi: float, name: str) -> float | None:
    if v.strip() == "":
        return None
    try:
        f = float(v)
    except ValueError:
        raise ValueError(f"{name} is not a number: {v!r}") from None
    if not lo <= f <= hi:
        raise ValueError(f"{name} out of range: {v!r}")
    return f


def parse(data: bytes, kind: str) -> tuple[list[tuple], int]:
    """Validated rows (network_cidr, country, region, city, lat, lon, asn, as_org) per CIDR network,
    and the number of source ranges."""
    if data[:2] == b"\x1f\x8b":
        try:
            data = gzip.decompress(data)
        except (OSError, EOFError) as exc:
            raise GeoLoadError(f"broken gzip file: {exc}") from None
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise GeoLoadError("file must be UTF-8") from None
    width = 8 if kind == "city" else 4
    out: list[tuple] = []
    prev_end: dict[int, int] = {}
    errors: list[str] = []
    ranges = 0
    for n, row in enumerate(csv.reader(io.StringIO(content, newline="")), start=1):
        if not row:
            continue
        if n == 1:
            try:
                ipaddress.ip_address(row[0].strip())
            except ValueError:
                continue                                    # header line
        try:
            if len(row) != width:
                raise ValueError(f"expected {width} fields, got {len(row)}")
            start, end = ipaddress.ip_address(row[0].strip()), ipaddress.ip_address(row[1].strip())
            if start.version != end.version or int(start) > int(end):
                raise ValueError("start and end must be one address family with start <= end")
            if start.version in prev_end and int(start) <= prev_end[start.version]:
                raise ValueError("ranges must be sorted and must not overlap")
            prev_end[start.version] = int(end)
            if kind == "city":
                cc = row[3].strip().upper()
                if cc == "ZZ" or cc == "":
                    cc = None
                elif not COUNTRY_RE.fullmatch(cc):
                    raise ValueError(f"country must be an ISO 3166 alpha-2 code: {row[3]!r}")
                vals = (cc, row[4].strip()[:100] or None, row[5].strip()[:100] or None,
                        _float(row[6], -90, 90, "latitude"), _float(row[7], -180, 180, "longitude"), None, None)
            else:
                a = row[2].strip()
                if not a.isdigit() or not 0 <= int(a) <= 4294967295:
                    raise ValueError(f"as_number must be 0-4294967295: {a!r}")
                vals = (None, None, None, None, None, int(a), row[3].strip()[:200] or None)
        except ValueError as exc:
            errors.append(f"line {n}: {exc}")
            if len(errors) >= 20:
                break
            continue
        ranges += 1
        for net in ipaddress.summarize_address_range(start, end):
            out.append((str(net), *vals))
    if errors:
        raise GeoLoadError(f"{len(errors)}{'+' if len(errors) >= 20 else ''} invalid line(s), nothing loaded: "
                           + "; ".join(errors))
    if not out:
        raise GeoLoadError("dataset contains no ranges")
    return out, ranges


def load_geoip(engine: Engine, path: Path, *, source: str, version_label: str | None = None, activate: bool = True,
               actor: Actor = SYSTEM) -> GeoLoadResult:
    data = Path(path).read_bytes()
    if len(data) > MAX_BYTES:
        raise GeoLoadError("file too large")
    return load_geoip_data(engine, data, source=source, version_label=version_label, activate=activate, actor=actor)


def load_geoip_data(engine: Engine, data: bytes, *, source: str, version_label: str | None = None,
                    activate: bool = True, actor: Actor = SYSTEM, digest: str | None = None,
                    source_info: dict | None = None) -> GeoLoadResult:
    """Load DB-IP layout content. ``digest`` / ``source_info`` (SEC-24): identity and provenance of the provider files
    the content was converted from (GeoLite2), recorded with the version and in the audit entry."""
    kind = kind_of(source)
    digest = digest or hashlib.sha256(data).hexdigest()
    version_label = version_label or digest[:12]
    with engine.connect() as conn:
        same = conn.execute(text("SELECT id, version_label, record_count, is_active FROM geoip_version "
                                 "WHERE source = :s AND sha256 = :h"), {"s": source, "h": digest}).first()
    if same is not None:
        return GeoLoadResult(same.id, source, kind, same.version_label, digest, -1, same.record_count, same.is_active,
                             already_loaded=True)
    rows, ranges = parse(data, kind)
    with engine.begin() as conn:
        if conn.execute(text("SELECT 1 FROM geoip_version WHERE source = :s AND version_label = :v"),
                        {"s": source, "v": version_label}).first():
            raise GeoLoadError(f"version label {version_label!r} already exists for source {source!r}")
        vid = conn.execute(text("INSERT INTO geoip_version (source, version_label, sha256, record_count, is_active) "
                                "VALUES (:s, :v, :h, :n, false) RETURNING id"),
                           {"s": source, "v": version_label, "h": digest, "n": len(rows)}).scalar_one()
        cur = conn.connection.driver_connection.cursor()
        with cur.copy("COPY geoip_range (version_id, network, country_code, region, city, latitude, longitude, asn, "
                      "as_org) FROM STDIN") as cp:
            for r in rows:
                cp.write_row((vid, *r))
        deactivated: list[int] = []
        if activate:
            deactivated = list(conn.execute(text(
                "UPDATE geoip_version SET is_active = false WHERE is_active AND id <> :id AND source LIKE :pat "
                "RETURNING id"), {"id": vid, "pat": f"%\\_{kind}"}).scalars())
            conn.execute(text("UPDATE geoip_version SET is_active = true WHERE id = :id"), {"id": vid})
        audit.append(conn, actor, "geo.load", target_type="geoip_version", target_ref=f"{source}:{version_label}",
                     details={"source": source, "kind": kind, "version_label": version_label, "sha256": digest,
                              "ranges": ranges, "networks": len(rows), "activated": activate,
                              "deactivated": deactivated, **({"source_files": source_info} if source_info else {})})
    return GeoLoadResult(vid, source, kind, version_label, digest, ranges, len(rows), activate, False, deactivated)


def activate_version(engine: Engine, version_id: int, actor: Actor = SYSTEM) -> None:
    with engine.begin() as conn:
        v = conn.execute(text("SELECT source, version_label FROM geoip_version WHERE id = :id"), {"id": version_id}).first()
        if v is None:
            raise GeoLoadError(f"unknown GeoIP version {version_id}")
        kind = kind_of(v.source)
        conn.execute(text("UPDATE geoip_version SET is_active = false WHERE is_active AND source LIKE :pat"),
                     {"pat": f"%\\_{kind}"})
        conn.execute(text("UPDATE geoip_version SET is_active = true WHERE id = :id"), {"id": version_id})
        audit.append(conn, actor, "geo.activate", target_type="geoip_version",
                     target_ref=f"{v.source}:{v.version_label}", details={"version_id": version_id, "kind": kind})
