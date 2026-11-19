"""Subscriber details, location history and web history (owner request 2026-11-11; IPDR-04, IPDR-07, IPDR-06, IPDR-08).

Read-only analytics on the case workbook tables (migration 0019) and the evidence tables; the API layer applies
permission, case, masking and audit exactly as for the other subscriber views.

* :func:`kyc`: the subscriber records (``subscriber_profile``) whose MSISDN / IMSI / IMEI equals the identifier.
  Asked by IMEI, it lists every SIM registered with that handset, which is how a SIM bought under another name shows.
* :func:`locations`: the subject's **serving cells** in time order, from IPDR sessions, AAA sessions and CDRs,
  resolved through ``cell_site`` (latest record per operator and cell ID). Consecutive records on the same site form
  one *stay*; between two stays the distance and the implied speed are given. A location is the serving cell's area
  (its coverage radius), never a handset GPS position.
* :func:`track` (E14): movement and traffic: the stays plus every connection drawn from the serving cell of that
  time to the GeoIP location of its destination, with its threat-intelligence category (map screen).
* :func:`web_history`: the subject's sessions to named destinations (domain from TLS SNI, DNS or the operator's
  record) and to threat-listed addresses (e.g. Tor relays, which carry no domain), in time order, with the
  threat-intelligence verdict, GeoIP location of the server and the serving cell at that time; a per-site summary;
  and the **device artefacts** of the subject's handsets (seized-phone records, e.g. .onion history), marked when
  they fall inside a Tor session seen by the operator. ISP records show the site (domain), never the page.
"""
from __future__ import annotations

import math
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics.cdr_source import DEFAULT_SOURCE, CdrSource
from app.ipdr.analytics.geodata import CAVEAT, GEO_COLUMNS, geo_of, lateral_sql
from app.ipdr.analytics.search import FlowSearch, SearchError, _iso, _limit, _plan_flows, _query_hash
from app.ipdr.analytics.subscriber import Subject, _bounds, _normalise, aaa_sessions

LOCATION_CAVEAT = ("A location is the area served by the cell the phone used (coverage radius shown), not a GPS "
                   "position; the phone may be anywhere within that area.")
WEB_CAVEAT = ("The operator's records name the site (domain from TLS SNI or DNS), not the page; encrypted traffic "
              "hides page addresses. Device artefacts come from the seized handset, not from the operator.")
TOR = ("tor_relay", "tor_exit", "darkweb_gateway")
FAST_KMH = 250          # faster than road or rail: a flight, or the phone was off on the way


# ============================================================================ subscriber details
_KYC_SQL = """
SELECT DISTINCT ON (coalesce(p.msisdn, ''), coalesce(p.imsi, ''), coalesce(p.imei, ''))
       p.msisdn, p.imsi, p.imei, p.full_name, p.address, p.city, p.state, p.pincode, p.email, p.alt_msisdn,
       p.id_document, p.connection_type, p.activation_date, p.device_model, o.code AS operator, o.name AS operator_name,
       p.ingest_batch_id, p.source_record_ref
  FROM subscriber_profile p JOIN operators o ON o.id = p.operator_id
 WHERE p.{col} = :v {op}
 ORDER BY coalesce(p.msisdn, ''), coalesce(p.imsi, ''), coalesce(p.imei, ''), p.ingest_time DESC, p.id"""


def kyc_records(conn: Connection, key: str, value: str, oid: int | None) -> list[dict]:
    rows = conn.execute(text(_KYC_SQL.format(col=key, op="AND p.operator_id = :op" if oid is not None else "")),
                        {"v": value, "op": oid}).all()
    return [{"msisdn": r.msisdn, "imsi": r.imsi, "imei": r.imei, "subscriber_name": r.full_name,
             "subscriber_address": r.address, "city": r.city, "state": r.state,
             "pincode": r.pincode, "subscriber_email": r.email, "alt_msisdn": r.alt_msisdn,
             "id_document": r.id_document, "connection_type": r.connection_type,
             "activation_date": r.activation_date.isoformat() if r.activation_date else None,
             "device_model": r.device_model, "operator": r.operator, "operator_name": r.operator_name,
             "ingest_batch_id": str(r.ingest_batch_id), "source_record_ref": r.source_record_ref} for r in rows]


# ============================================================================ location history
def _sites(conn: Connection, keys: set[tuple[int, str]]) -> dict[tuple[int, str], dict]:
    if not keys:
        return {}
    ops, cells = zip(*sorted(keys))
    rows = conn.execute(text("""
        SELECT DISTINCT ON (c.operator_id, c.cell_id) c.operator_id, c.cell_id, c.site_id, c.site_name, c.latitude,
               c.longitude, c.azimuth, c.coverage_m, c.city, c.state, c.address
          FROM cell_site c JOIN unnest(CAST(:ops AS int[]), CAST(:cells AS text[])) AS k(op, cell)
            ON c.operator_id = k.op AND c.cell_id = k.cell
         ORDER BY c.operator_id, c.cell_id, c.ingest_time DESC, c.id"""), {"ops": list(ops), "cells": list(cells)}).all()
    return {(r.operator_id, r.cell_id): dict(r._mapping) for r in rows}


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * 6371.0088 * math.asin(math.sqrt(a))


def _cell_key(cell: str | None, lac: str | None = None) -> str | None:
    """CDR cells may come as 'LAC-CI'; the cell reference is keyed by the cell ID alone."""
    if not cell:
        return None
    return cell[len(lac) + 1:] if lac and cell.startswith(f"{lac}-") else cell


def locations(conn: Connection, s: Subject, *, max_days: int = 31, cdr_source: CdrSource = DEFAULT_SOURCE) -> dict:
    q, key, value, oid = _normalise(conn, s, max_days)
    lo, hi = _bounds(q)
    obs: list[tuple[datetime, int, str, str]] = []         # (time, operator, cell, source)
    plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
    for r in conn.execute(text(f"SELECT f.session_start, f.operator_id, f.cell_id FROM ({plan.branches(plan.where, False)}) f "
                               f"WHERE f.cell_id IS NOT NULL"), plan.params):
        obs.append((r.session_start, r.operator_id, r.cell_id, "ipdr"))
    for a in aaa_sessions(conn, key, value, lo, hi, oid):
        if a["cell_id"] and a["acct_start"] >= lo:
            obs.append((a["acct_start"], a["operator_id"], a["cell_id"], "aaa"))
    op_ids = dict(conn.execute(text("SELECT code, id FROM operators")).all())
    for c in cdr_source.served_events(conn, key, value, lo, hi, oid):
        cell = _cell_key(c["cell_id"], c["lac"])
        if cell and c["operator"] in op_ids:
            obs.append((c["start_time"], op_ids[c["operator"]], cell, "cdr"))
    obs.sort(key=lambda o: (o[0], o[3], o[2]))
    sites = _sites(conn, {(o[1], o[2]) for o in obs})

    stays: list[dict] = []
    unknown: dict[str, int] = {}
    for t, op, cell, src in obs:
        site = sites.get((op, cell))
        if site is None:
            unknown[cell] = unknown.get(cell, 0) + 1
            continue
        place = site["site_id"] or site["site_name"]
        last = stays[-1] if stays else None
        if last is not None and last["_place"] == place:
            last["to"], last["events"] = t, last["events"] + 1
            last["sources"][src] = last["sources"].get(src, 0) + 1
            last["cells"].add(cell)
            continue
        stays.append({"_place": place, "from": t, "to": t, "events": 1, "sources": {src: 1}, "cells": {cell},
                      "site_id": site["site_id"], "site_name": site["site_name"], "city": site["city"],
                      "state": site["state"], "latitude": site["latitude"], "longitude": site["longitude"],
                      "coverage_m": site["coverage_m"], "address": site["address"]})
    moves = []
    for a, b in zip(stays, stays[1:]):
        km = haversine_km(a["latitude"], a["longitude"], b["latitude"], b["longitude"])
        hours = max((b["from"] - a["to"]).total_seconds() / 3600, 1 / 60)
        speed = km / hours
        moves.append({"from_site": a["site_name"], "to_site": b["site_name"], "from_city": a["city"], "to_city": b["city"],
                      "left": _iso(a["to"]), "arrived": _iso(b["from"]), "distance_km": round(km, 1),
                      "gap_minutes": round(hours * 60), "speed_kmh": round(speed),
                      "note": ("faster than road or rail: a flight, or the phone was off on the way" if km > 50 and
                               speed > FAST_KMH else "")})
    cities: list[dict] = []
    for st in stays:
        if not cities or cities[-1]["city"] != st["city"]:
            cities.append({"city": st["city"], "state": st["state"], "from": _iso(st["from"]), "to": _iso(st["to"])})
        else:
            cities[-1]["to"] = _iso(st["to"])
    out_stays = [{k: v for k, v in st.items() if not k.startswith("_")} | {
        "from": _iso(st["from"]), "to": _iso(st["to"]), "cells": sorted(st["cells"])} for st in stays]
    return {"query": q, "query_sha256": _query_hash("subscriber_locations", q), "observations": len(obs),
            "stays": out_stays, "moves": moves, "cities": cities,
            "unknown_cells": [{"cell_id": k, "events": v} for k, v in sorted(unknown.items(), key=lambda i: -i[1])],
            "caveat": LOCATION_CAVEAT}


# ============================================================================ web history
def web_history(conn: Connection, s: Subject, *, limit: int = 1000, max_days: int = 31, max_limit: int = 5000) -> dict:
    q, key, value, oid = _normalise(conn, s, max_days)
    limit = _limit(limit, max_limit)
    lo, hi = _bounds(q)
    plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
    fs = plan.branches(plan.where, False)
    rows = conn.execute(text(f"""
        WITH fs AS ({fs}),
        t AS (SELECT fs.event_id, array_agg(DISTINCT m.category ORDER BY m.category) AS cats,
                     max(i.score) AS score
                FROM fs JOIN ti_match m ON m.event_id = fs.event_id AND m.session_start = fs.session_start
                JOIN ti_indicator i ON i.id = m.indicator_id GROUP BY fs.event_id),
        w AS (SELECT fs.*, t.cats, t.score FROM fs LEFT JOIN t ON t.event_id = fs.event_id
               WHERE fs.dst_domain IS NOT NULL OR t.cats IS NOT NULL)
        SELECT w.event_id, w.session_start, w.session_end, w.dst_domain, w.domain_source, host(w.dst_ip) AS dst_ip,
               w.dst_port, w.protocol, w.bytes_up, w.bytes_down, w.cell_id, w.operator_id, w.cats, w.score,
               w.ingest_batch_id, w.source_record_ref, {GEO_COLUMNS}
          FROM w {lateral_sql('w.dst_ip')}
         ORDER BY w.session_start, w.event_id"""), plan.params).all()
    sites = _sites(conn, {(r.operator_id, r.cell_id) for r in rows if r.cell_id})

    visits, summary, cats = [], {}, {}
    tor_windows: list[tuple[datetime, datetime, str]] = []
    for r in rows:
        label = r.dst_domain or (f"{r.dst_ip} (Tor relay)" if r.cats and set(r.cats) & set(TOR) else r.dst_ip)
        site = sites.get((r.operator_id, r.cell_id)) if r.cell_id else None
        geo = geo_of(dict(r._mapping))
        categories = list(r.cats or [])
        if set(categories) & set(TOR):
            tor_windows.append((r.session_start, r.session_end, r.dst_ip))
        for c in categories:
            cats[c] = cats.get(c, 0) + 1
        sm = summary.setdefault(label, {"site": label, "domain": r.dst_domain, "visits": 0, "bytes_up": 0,
                                        "bytes_down": 0, "first": r.session_start, "last": r.session_start,
                                        "categories": set(), "country": geo["country"], "city": geo["city"]})
        sm["visits"] += 1
        sm["bytes_up"] += r.bytes_up
        sm["bytes_down"] += r.bytes_down
        sm["last"] = r.session_start
        sm["categories"] |= set(categories)
        if len(visits) < limit:
            visits.append({"event_id": str(r.event_id), "start": _iso(r.session_start), "end": _iso(r.session_end),
                           "site": label, "domain": r.dst_domain, "domain_source": r.domain_source, "dst_ip": r.dst_ip,
                           "dst_port": r.dst_port, "protocol": r.protocol, "bytes_up": r.bytes_up,
                           "bytes_down": r.bytes_down, "ti_categories": categories, "ti_score": r.score,
                           "geo": geo, "cell_id": r.cell_id,
                           "place": None if site is None else f"{site['site_name']}, {site['city']}",
                           "ingest_batch_id": str(r.ingest_batch_id), "source_record_ref": r.source_record_ref})

    # Device artefacts of the subject's handsets: the IMEI itself, or the IMEIs seen with the MSISDN / IMSI.
    if key == "imei":
        imeis = [value]
    else:
        imeis = sorted({x for x in conn.execute(text(f"SELECT DISTINCT imei FROM ({fs}) f WHERE imei IS NOT NULL"),
                                                plan.params).scalars()}
                       | {a["imei"] for a in aaa_sessions(conn, key, value, lo, hi, oid) if a["imei"]})
    arts = conn.execute(text("""
        SELECT d.id, d.observed_at, d.artefact_type, d.url, d.host, d.title, d.source, d.note, d.msisdn, d.imsi, d.imei,
               d.ingest_batch_id, d.source_record_ref
          FROM device_artefact d
         WHERE (d.imei = ANY(CAST(:imeis AS text[])) OR d.{col} = :v) AND d.observed_at >= :lo AND d.observed_at < :hi
         ORDER BY d.observed_at, d.id""".format(col=key)), {"imeis": imeis, "v": value, "lo": lo, "hi": hi}).all()
    artefacts = []
    for a in arts:
        during = next((ip for st, en, ip in tor_windows if st <= a.observed_at <= en), None)
        artefacts.append({"id": str(a.id), "observed_at": _iso(a.observed_at), "artefact_type": a.artefact_type,
                          "url": a.url, "host": a.host, "title": a.title, "source": a.source, "note": a.note,
                          "imei": a.imei, "msisdn": a.msisdn, "is_onion": bool(a.host and a.host.endswith(".onion")),
                          "during_tor_session": during is not None, "tor_relay": during,
                          "ingest_batch_id": str(a.ingest_batch_id), "source_record_ref": a.source_record_ref})

    sites_out = sorted(({**v, "categories": sorted(v["categories"]), "first": _iso(v["first"]), "last": _iso(v["last"])}
                        for v in summary.values()), key=lambda v: (-v["visits"], v["site"]))
    return {"query": q, "query_sha256": _query_hash("subscriber_web_history", {**q, "limit": limit}),
            "total": len(rows), "returned": len(visits), "visits": visits, "sites": sites_out,
            "ti_categories": cats, "tor_sessions": len(tor_windows), "artefacts": artefacts,
            "artefact_imeis": imeis, "datasets": plan.geo, "caveat": WEB_CAVEAT, "geo_caveat": CAVEAT}


# ============================================================================ movement and traffic (E14, IPDR-08)
TRACK_CAVEAT = ("Each line starts at the serving cell the phone used at that time (the cell's coverage area, not a GPS "
                "position) and ends where the destination address is registered or hosted (often a data centre or CDN).")
_CATEGORY_ORDER = (("tor", TOR), ("phishing", ("phishing",)), ("botnet", ("botnet_cc",)), ("malware", ("malware",)),
                   ("vpn", ("vpn", "proxy")))


def traffic_category(cats) -> str:
    """One display class per connection: the most serious threat-intelligence category, else ``normal``."""
    found = set(cats or ())
    for name, members in _CATEGORY_ORDER:
        if found & set(members):
            return name
    return "other" if found else "normal"


def track(conn: Connection, s: Subject, *, limit: int = 5000, max_days: int = 31, max_limit: int = 5000,
          cdr_source: CdrSource = DEFAULT_SOURCE) -> dict:
    """Movement and traffic of one subject (owner request 2026-11-11, E14): the serving-cell stays in time order
    (exactly :func:`locations`) and every connection with its **origin** (the serving cell at that time; when the
    record's cell is unknown, the stay covering that time, marked ``inferred``), its **destination** (GeoIP of the
    destination address at query time) and its threat-intelligence category. Flows are found with the same
    attribution as Search (identity on the record, or through the subscriber's AAA session)."""
    limit = _limit(limit, max_limit)
    loc = locations(conn, s, max_days=max_days, cdr_source=cdr_source)
    q, key, value, oid = _normalise(conn, s, max_days)
    lo, hi = _bounds(q)
    plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
    fs = plan.branches(plan.where, False)
    rows = conn.execute(text(f"""
        WITH fs AS ({fs}),
        t AS (SELECT fs.event_id, array_agg(DISTINCT m.category ORDER BY m.category) AS cats
                FROM fs JOIN ti_match m ON m.event_id = fs.event_id AND m.session_start = fs.session_start
               GROUP BY fs.event_id)
        SELECT fs.event_id, fs.session_start, fs.session_end, fs.dst_domain, host(fs.dst_ip) AS dst_ip, fs.dst_port,
               fs.protocol, fs.bytes_up, fs.bytes_down, fs.cell_id, fs.operator_id, t.cats, fs.source_record_ref,
               {GEO_COLUMNS}
          FROM fs LEFT JOIN t ON t.event_id = fs.event_id {lateral_sql('fs.dst_ip')}
         ORDER BY fs.session_start, fs.event_id"""), plan.params).all()
    sites = _sites(conn, {(r.operator_id, r.cell_id) for r in rows if r.cell_id})
    stays = [(datetime.fromisoformat(st["from"].replace("Z", "+00:00")), st) for st in loc["stays"]]

    def stay_at(t: datetime) -> dict | None:
        best = None
        for start, st in stays:
            if start > t:
                break
            best = st
        return best

    flows, cats = [], {}
    located = no_origin = no_dest = 0
    for r in rows:
        site = sites.get((r.operator_id, r.cell_id)) if r.cell_id else None
        inferred = site is None
        if site is None:
            site = stay_at(r.session_start)
        geo = geo_of(dict(r._mapping))
        category = traffic_category(r.cats)
        cats[category] = cats.get(category, 0) + 1
        has_origin = site is not None
        has_dest = geo["latitude"] is not None and geo["longitude"] is not None
        no_origin += not has_origin
        no_dest += not has_dest
        located += has_origin and has_dest
        if len(flows) >= limit:
            continue
        flows.append({
            "event_id": str(r.event_id), "start": _iso(r.session_start), "end": _iso(r.session_end),
            "domain": r.dst_domain, "dst_ip": r.dst_ip, "dst_port": r.dst_port, "protocol": r.protocol,
            "bytes_up": r.bytes_up, "bytes_down": r.bytes_down, "category": category,
            "ti_categories": list(r.cats or []), "cell_id": r.cell_id, "source_record_ref": r.source_record_ref,
            "origin": None if not has_origin else {
                "site_name": site["site_name"], "city": site["city"], "state": site["state"],
                "latitude": site["latitude"], "longitude": site["longitude"], "coverage_m": site["coverage_m"],
                "inferred": inferred},
            "destination": {**geo, "located": has_dest}})
    return {"query": q, "query_sha256": _query_hash("subscriber_track", {**q, "limit": limit}),
            "stays": loc["stays"], "moves": loc["moves"], "cities": loc["cities"], "unknown_cells": loc["unknown_cells"],
            "total": len(rows), "returned": len(flows), "truncated": len(rows) > len(flows), "located": located,
            "without_origin": no_origin, "without_destination": no_dest, "categories": cats, "flows": flows,
            "datasets": plan.geo, "caveat": TRACK_CAVEAT, "location_caveat": LOCATION_CAVEAT, "geo_caveat": CAVEAT}


def kyc(conn: Connection, s: Subject, *, max_days: int = 31) -> dict:
    q, key, value, oid = _normalise(conn, s, max_days)
    return {"query": q, "query_sha256": _query_hash("subscriber_kyc", q), "records": kyc_records(conn, key, value, oid)}


__all__ = ["kyc", "kyc_records", "locations", "web_history", "track", "traffic_category", "haversine_km",
           "SearchError"]
