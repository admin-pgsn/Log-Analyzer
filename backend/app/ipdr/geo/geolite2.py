"""MaxMind GeoLite2 CSV → DB-IP layout (SEC-24, IPDR-08).

GeoLite2 is distributed as CSV files (account and licence key required; the files are fetched by the owner, the
module never downloads anything):

* City: ``GeoLite2-City-Blocks-IPv4.csv`` / ``-IPv6.csv`` (``network,geoname_id,registered_country_geoname_id,…,
  latitude,longitude,…``) and ``GeoLite2-City-Locations-en.csv`` (``geoname_id,locale_code,continent_code,…,
  country_iso_code,…,subdivision_1_name,…,city_name,…``).
* ASN: ``GeoLite2-ASN-Blocks-IPv4.csv`` / ``-IPv6.csv`` (``network,autonomous_system_number,
  autonomous_system_organization``).

Columns are read by header name, so additional columns of newer releases (e.g. ``is_anycast``) are ignored. A block
without a city location falls back to its registered country. Each network becomes one start–end range; the rows are
sorted per address family, which the loader requires (non-overlapping, ascending). The version's SHA-256 covers every
input file (name and hash, in a fixed order), and each file's hash goes into the audit entry. Licence: GeoLite2 is
under the MaxMind GeoLite2 EULA (attribution required, no redistribution); DB-IP Lite under CC BY 4.0.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import io
import ipaddress
from dataclasses import dataclass
from pathlib import Path

from app.ipdr.geo.loader import GeoLoadError

CITY_BLOCK_COLUMNS = {"network", "geoname_id", "registered_country_geoname_id", "latitude", "longitude"}
LOCATION_COLUMNS = {"geoname_id", "continent_code", "country_iso_code", "subdivision_1_name", "city_name"}
ASN_COLUMNS = {"network", "autonomous_system_number", "autonomous_system_organization"}


@dataclass
class GeoConverted:
    kind: str
    data: bytes                      # DB-IP layout CSV
    digest: str
    files: list[dict]                # [{"name","sha256","bytes","rows"}]
    networks: int


def _read(path: Path) -> tuple[list[dict], dict]:
    raw = Path(path).read_bytes()
    meta = {"name": Path(path).name, "sha256": hashlib.sha256(raw).hexdigest(), "bytes": len(raw)}
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise GeoLoadError(f"{meta['name']}: not UTF-8") from None
    rows = list(csv.DictReader(io.StringIO(text, newline="")))
    meta["rows"] = len(rows)
    return rows, meta


def _need(rows: list[dict], cols: set[str], name: str) -> None:
    have = set(rows[0].keys()) if rows else set()
    missing = cols - have
    if not rows or missing:
        raise GeoLoadError(f"{name}: not a GeoLite2 file of this kind (missing columns {sorted(missing) or 'all'})")


def _range(network: str, name: str, n: int) -> tuple[ipaddress._BaseAddress, ipaddress._BaseAddress]:
    try:
        net = ipaddress.ip_network(network.strip(), strict=True)
    except ValueError:
        raise GeoLoadError(f"{name} row {n}: invalid network {network!r}") from None
    return net.network_address, net.broadcast_address


def _digest(kind: str, files: list[dict]) -> str:
    lines = [f"geolite2_{kind}"] + [f"{f['name']} {f['sha256']}" for f in sorted(files, key=lambda x: x["name"])]
    return hashlib.sha256("\n".join(lines).encode()).hexdigest()


def _csv(rows: list[tuple]) -> bytes:
    rows.sort(key=lambda r: (r[0].version, int(r[0])))
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    for r in rows:
        w.writerow([str(r[0]), str(r[1]), *r[2:]])
    return out.getvalue().encode("utf-8")


def convert_city(blocks: list[Path], locations: Path) -> GeoConverted:
    if not blocks:
        raise GeoLoadError("give at least one City blocks file")
    loc_rows, loc_meta = _read(locations)
    _need(loc_rows, LOCATION_COLUMNS, loc_meta["name"])
    loc = {r["geoname_id"]: r for r in loc_rows}
    out: list[tuple] = []
    files = [loc_meta]
    for path in blocks:
        rows, meta = _read(path)
        _need(rows, CITY_BLOCK_COLUMNS, meta["name"])
        files.append(meta)
        for n, r in enumerate(rows, start=2):
            start, end = _range(r["network"], meta["name"], n)
            place = loc.get(r["geoname_id"]) or loc.get(r["registered_country_geoname_id"]) or {}
            out.append((start, end, place.get("continent_code", ""), place.get("country_iso_code", "") or "ZZ",
                        place.get("subdivision_1_name", ""), place.get("city_name", ""),
                        r.get("latitude", ""), r.get("longitude", "")))
    return GeoConverted("city", _csv(out), _digest("city", files), files, len(out))


def convert_asn(blocks: list[Path]) -> GeoConverted:
    if not blocks:
        raise GeoLoadError("give at least one ASN blocks file")
    out: list[tuple] = []
    files = []
    for path in blocks:
        rows, meta = _read(path)
        _need(rows, ASN_COLUMNS, meta["name"])
        files.append(meta)
        for n, r in enumerate(rows, start=2):
            start, end = _range(r["network"], meta["name"], n)
            out.append((start, end, r["autonomous_system_number"].strip(), r["autonomous_system_organization"].strip()))
    return GeoConverted("asn", _csv(out), _digest("asn", files), files, len(out))
