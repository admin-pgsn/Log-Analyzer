"""Subscriber 360, session timeline and CDR↔IPDR correlation (IPDR-04, IPDR-07; ARCHITECTURE §6.2).

Part of the ``AnalyticsStore`` swap point (§14.4); CDRs come through the ``CdrSource`` swap point.
Read-only: authorisation, masking and auditing are applied by the API layer.

**Anchor.** Every query names exactly one identifier (MSISDN, IMSI or IMEI). Each source is matched
on that identifier only, with no transitive expansion to other identifiers:

* AAA sessions: the column equals the identifier; a session without Stop ends at the next session
  start on the same address (the SEC-07/08 rule);
* flows: ``search.flow_set``: the flow's own identifier, or, for flows without identifiers, the
  covering AAA session (SEC-08 attribution);
* CDRs: the **served** side (``a_msisdn``/``imsi``/``imei``); ``b_number`` is the other party;
* NAT allocations: through the subject's AAA sessions (same operator, private IP = framed IP,
  allocation overlapping the session).

**Identity history and swaps.** Distinct (MSISDN, IMSI, IMEI) tuples are collected per source with
first/last seen. A *device change* is the same IMSI with a different IMEI; a *SIM change* is the same
IMEI with a different IMSI/MSISDN, or the same MSISDN with a different IMSI. Unknown (NULL) parts never
count as a difference. The change window runs from the old tuple's last sighting to the new tuple's
first sighting, per source as evidence; ``interleaved`` marks alternating use.
"""
from __future__ import annotations

import bisect
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics.cdr_source import DEFAULT_SOURCE, CdrSource
from app.ipdr.analytics.geodata import CAVEAT, GEO_COLUMNS, geo_of, lateral_sql
from app.ipdr.analytics.search import (
    IDENTITY_KEYS, FlowSearch, SearchError, _decode_cursor, _encode_cursor, _identity, _iso, _limit, _operator_id,
    _plan_flows, _query_hash, _time_range,
)

UTC = timezone.utc
KINDS = ("aaa_session", "nat_allocation", "cdr", "flow")
RANK = {k: i for i, k in enumerate(KINDS)}
INF = datetime.max.replace(tzinfo=UTC)


@dataclass
class Subject:
    time_from: datetime
    time_to: datetime
    msisdn: str | None = None
    imsi: str | None = None
    imei: str | None = None
    operator: str | None = None


def _normalise(conn: Connection, s: Subject, max_days: int) -> tuple[dict, str, str, int | None]:
    lo, hi = _time_range(s.time_from, s.time_to, max_days)
    ident = {k: _identity(k, getattr(s, k)) for k in IDENTITY_KEYS}
    given = [k for k, v in ident.items() if v]
    if len(given) != 1:
        raise SearchError("give exactly one of msisdn, imsi, imei")
    key = given[0]
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "operator": s.operator or None, **ident}
    return q, key, ident[key], _operator_id(conn, q["operator"])


def _bounds(q: dict) -> tuple[datetime, datetime]:
    return (datetime.fromisoformat(q["time_from"].replace("Z", "+00:00")),
            datetime.fromisoformat(q["time_to"].replace("Z", "+00:00")))


# ============================================================================ AAA sessions and NAT allocations
_AAA_SQL = """
SELECT a.id, a.operator_id, o.code AS operator, host(a.framed_ip) AS framed_ip, a.msisdn, a.imsi, a.imei, a.imeisv,
       a.session_id, host(a.nas_ip) AS nas_ip, a.acct_start, a.acct_stop, a.last_interim, a.rat_type, a.cell_id,
       a.ingest_batch_id, a.source_record_ref, nx.next_start, coalesce(a.acct_stop, nx.next_start) AS effective_end
  FROM aaa_session a JOIN operators o ON o.id = a.operator_id
  LEFT JOIN LATERAL (SELECT min(a2.acct_start) AS next_start FROM aaa_session a2
                      WHERE a.acct_stop IS NULL AND a2.operator_id = a.operator_id
                        AND a2.framed_ip = a.framed_ip AND a2.acct_start > a.acct_start) nx ON true
 WHERE a.{col} = :v AND a.acct_start < :hi
   AND (a.acct_stop >= :lo OR (a.acct_stop IS NULL AND (nx.next_start IS NULL OR nx.next_start > :lo))) {op}
 ORDER BY a.acct_start, a.id"""


def aaa_sessions(conn: Connection, key: str, value: str, lo: datetime, hi: datetime, oid: int | None) -> list[dict]:
    rows = conn.execute(text(_AAA_SQL.format(col=key, op="AND a.operator_id = :op" if oid is not None else "")),
                        {"v": value, "lo": lo, "hi": hi, "op": oid}).all()
    return [dict(r._mapping) for r in rows]


def session_active(s: dict, t: datetime) -> bool:
    """Same rule as search: Stop known → inclusive; Stop missing → until the next session start (exclusive)."""
    if t < s["acct_start"]:
        return False
    if s["acct_stop"] is not None:
        return t <= s["acct_stop"]
    return s["next_start"] is None or t < s["next_start"]


def nat_allocations(conn: Connection, sessions: list[dict], lo: datetime, hi: datetime) -> list[dict]:
    """Allocations of the sessions' private addresses that overlap a session (strict overlap) and the window."""
    if not sessions:
        return []
    rows = conn.execute(text("""
        SELECT DISTINCT ON (n.id) n.id, host(n.public_ip) AS public_ip, n.port_start, n.port_end,
               host(n.private_ip) AS private_ip, n.nat_device, n.event_kind, n.alloc_start, n.alloc_end,
               n.ingest_batch_id, n.source_record_ref, s.id AS aaa_id
          FROM unnest(CAST(:ids AS uuid[]), CAST(:ops AS int[]), CAST(:ips AS inet[]), CAST(:st AS timestamptz[]),
                      CAST(:en AS timestamptz[])) AS s(id, operator_id, framed_ip, acct_start, eff_end)
          JOIN nat_translation n ON n.operator_id = s.operator_id AND n.private_ip = s.framed_ip
               AND n.alloc_start < coalesce(s.eff_end, 'infinity') AND coalesce(n.alloc_end, 'infinity') > s.acct_start
         WHERE n.alloc_start < :hi AND coalesce(n.alloc_end, 'infinity') >= :lo
         ORDER BY n.id, s.acct_start"""),
        {"ids": [s["id"] for s in sessions], "ops": [s["operator_id"] for s in sessions],
         "ips": [s["framed_ip"] for s in sessions], "st": [s["acct_start"] for s in sessions],
         "en": [s["effective_end"] for s in sessions], "lo": lo, "hi": hi}).all()
    return sorted((dict(r._mapping) for r in rows), key=lambda n: (n["alloc_start"], str(n["id"])))


# ============================================================================ identity history
def _merge_identity(acc: dict, src: str, msisdn, imsi, imei, first: datetime, last: datetime, n: int) -> None:
    t = acc.setdefault((msisdn, imsi, imei), {"msisdn": msisdn, "imsi": imsi, "imei": imei, "sources": {}})
    s = t["sources"].setdefault(src, {"count": 0, "first_seen": first, "last_seen": last})
    s["count"] += n
    s["first_seen"], s["last_seen"] = min(s["first_seen"], first), max(s["last_seen"], last)


def _differs(a, b) -> bool:
    return a is not None and b is not None and a != b


def detect_changes(identities: list[dict]) -> list[dict]:
    out = []
    for i, a in enumerate(identities):
        for b in identities[i + 1:]:
            if a["imsi"] is not None and a["imsi"] == b["imsi"] and _differs(a["imei"], b["imei"]):
                kind = "device_change"
            elif a["imei"] is not None and a["imei"] == b["imei"] and (
                    _differs(a["imsi"], b["imsi"]) or _differs(a["msisdn"], b["msisdn"])):
                kind = "sim_change"
            elif a["msisdn"] is not None and a["msisdn"] == b["msisdn"] and _differs(a["imsi"], b["imsi"]):
                kind = "sim_change"
            else:
                continue
            evidence = {src: {"old_last_seen": _iso(a["sources"][src]["last_seen"]),
                              "new_first_seen": _iso(b["sources"][src]["first_seen"])}
                        for src in ("aaa", "cdr", "flow") if src in a["sources"] and src in b["sources"]}
            out.append({"kind": kind,
                        "old": {k: a[k] for k in ("msisdn", "imsi", "imei")},
                        "new": {k: b[k] for k in ("msisdn", "imsi", "imei")},
                        "window_from": _iso(a["last_seen"]), "window_to": _iso(b["first_seen"]),
                        "interleaved": a["last_seen"] > b["first_seen"], "evidence": evidence})
    return out


def identity_history(conn: Connection, sessions: list[dict], cdrs: list[dict], flows_sql: str,
                     params: dict) -> list[dict]:
    acc: dict = {}
    for s in sessions:
        _merge_identity(acc, "aaa", s["msisdn"], s["imsi"], s["imei"], s["acct_start"],
                        s["effective_end"] or s["last_interim"] or s["acct_start"], 1)
    for c in cdrs:
        _merge_identity(acc, "cdr", c["a_msisdn"], c["imsi"], c["imei"], c["start_time"], c["start_time"], 1)
    for r in conn.execute(text(f"SELECT msisdn, imsi, imei, min(session_start) AS f, max(session_start) AS l, count(*) AS n "
                               f"FROM ({flows_sql}) fs WHERE attribution <> 'none' GROUP BY 1, 2, 3"), params):
        _merge_identity(acc, "flow", r.msisdn, r.imsi, r.imei, r.f, r.l, r.n)
    out = []
    for t in acc.values():
        t["first_seen"] = min(s["first_seen"] for s in t["sources"].values())
        t["last_seen"] = max(s["last_seen"] for s in t["sources"].values())
        out.append(t)
    out.sort(key=lambda t: (t["first_seen"], str(t["msisdn"]), str(t["imsi"]), str(t["imei"])))
    return out


def _identity_out(t: dict) -> dict:
    return {"msisdn": t["msisdn"], "imsi": t["imsi"], "imei": t["imei"], "first_seen": _iso(t["first_seen"]),
            "last_seen": _iso(t["last_seen"]),
            "sources": {k: {"count": v["count"], "first_seen": _iso(v["first_seen"]), "last_seen": _iso(v["last_seen"])}
                        for k, v in t["sources"].items()}}


# ============================================================================ subscriber 360
def profile_360(conn: Connection, s: Subject, *, top_n: int = 10, max_days: int = 31,
                cdr_source: CdrSource = DEFAULT_SOURCE) -> dict:
    if not 1 <= top_n <= 50:
        raise SearchError("top_n must be 1-50")
    q, key, value, oid = _normalise(conn, s, max_days)
    lo, hi = _bounds(q)
    plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
    fs, params = plan.branches(plan.where, False), dict(plan.params, top=top_n)
    sessions = aaa_sessions(conn, key, value, lo, hi, oid)
    allocs = nat_allocations(conn, sessions, lo, hi)
    cdrs = cdr_source.served_events(conn, key, value, lo, hi, oid)
    identities = identity_history(conn, sessions, cdrs, fs, params)

    framed: dict[str, int] = {}
    rats: dict[str, int] = {}
    for x in sessions:
        framed[x["framed_ip"]] = framed.get(x["framed_ip"], 0) + 1
        rats[x["rat_type"] or "unknown"] = rats.get(x["rat_type"] or "unknown", 0) + 1
    public: dict[str, dict] = {}
    for n in allocs:
        p = public.setdefault(n["public_ip"], {"public_ip": n["public_ip"], "allocations": 0, "port_blocks": set()})
        p["allocations"] += 1
        p["port_blocks"].add(f"{n['port_start']}-{n['port_end']}")

    d = conn.execute(text(f"""SELECT count(*) AS flows, count(*) FILTER (WHERE aaa_id IS NOT NULL) AS via_aaa,
                                     coalesce(sum(bytes_up), 0) AS up, coalesce(sum(bytes_down), 0) AS down,
                                     min(session_start) AS f, max(session_start) AS l FROM ({fs}) fs"""), params).one()
    per_day = conn.execute(text(f"""SELECT (session_start AT TIME ZONE 'UTC')::date AS day, count(*) AS flows,
                                           sum(bytes_up) AS up, sum(bytes_down) AS down
                                      FROM ({fs}) fs GROUP BY 1 ORDER BY 1"""), params).all()
    dests = conn.execute(text(f"""
        WITH fs AS ({fs}),
        d AS (SELECT dst_ip, count(*) AS flows, sum(bytes_up) AS up, sum(bytes_down) AS down,
                     min(session_start) AS f, max(session_start) AS l,
                     mode() WITHIN GROUP (ORDER BY dst_domain) AS domain,
                     array_agg(DISTINCT dst_port ORDER BY dst_port) FILTER (WHERE dst_port IS NOT NULL) AS ports
                FROM fs GROUP BY dst_ip ORDER BY sum(bytes_up) + sum(bytes_down) DESC, dst_ip LIMIT :top),
        t AS (SELECT fs.dst_ip, array_agg(DISTINCT m.category ORDER BY m.category) AS cats
                FROM fs JOIN ti_match m ON m.event_id = fs.event_id AND m.session_start = fs.session_start
               WHERE fs.dst_ip IN (SELECT dst_ip FROM d) GROUP BY fs.dst_ip)
        SELECT host(d.dst_ip) AS ip, d.flows, d.up, d.down, d.f, d.l, d.domain, d.ports, t.cats, {GEO_COLUMNS}
          FROM d LEFT JOIN t ON t.dst_ip = d.dst_ip {lateral_sql('d.dst_ip')}
         ORDER BY d.up + d.down DESC, d.dst_ip"""), params).all()
    ti = conn.execute(text(f"""SELECT m.category, count(DISTINCT fs.event_id) AS flows, count(DISTINCT m.indicator_id) AS ind
                                 FROM ({fs}) fs JOIN ti_match m ON m.event_id = fs.event_id
                                  AND m.session_start = fs.session_start GROUP BY 1 ORDER BY 1"""), params).all()

    by_type: dict[str, int] = {}
    cells: dict[str, int] = {}
    contacts: dict[str, dict] = {}
    voice_s = 0
    for c in cdrs:
        k = f"{c['record_type']}_{c['direction']}"
        by_type[k] = by_type.get(k, 0) + 1
        if c["record_type"] == "voice":
            voice_s += c["duration_s"]
        if c["lac"] or c["cell_id"]:
            cell = f"{c['lac'] or ''}-{c['cell_id'] or ''}"
            cells[cell] = cells.get(cell, 0) + 1
        if c["b_number"]:
            ct = contacts.setdefault(c["b_number"], {"b_number": c["b_number"], "events": 0, "voice_mo": 0, "voice_mt": 0,
                                                      "sms_mo": 0, "sms_mt": 0, "voice_seconds": 0,
                                                      "first": c["start_time"], "last": c["start_time"]})
            ct["events"] += 1
            ct[k] += 1
            if c["record_type"] == "voice":
                ct["voice_seconds"] += c["duration_s"]
            ct["first"], ct["last"] = min(ct["first"], c["start_time"]), max(ct["last"], c["start_time"])
    top_contacts = sorted(contacts.values(), key=lambda x: (-x["events"], -x["voice_seconds"], x["b_number"]))[:top_n]

    return {
        "query": q, "query_sha256": _query_hash("subscriber_360", {**q, "top_n": top_n}),
        "identities": [_identity_out(t) for t in identities], "changes": detect_changes(identities),
        "aaa": {"sessions": len(sessions), "stop_missing": sum(1 for x in sessions if x["acct_stop"] is None),
                "first_start": _iso(min((x["acct_start"] for x in sessions), default=None)),
                "last_end": _iso(max((x["effective_end"] or x["acct_start"] for x in sessions), default=None)),
                "framed_ips": [{"framed_ip": ip, "sessions": n} for ip, n in sorted(framed.items(), key=lambda i: (-i[1], i[0]))],
                "rat_types": rats},
        "nat": {"allocations": len(allocs),
                "public_ips": [{**p, "port_blocks": sorted(p["port_blocks"])}
                               for p in sorted(public.values(), key=lambda p: (-p["allocations"], p["public_ip"]))]},
        "data": {"flows": d.flows, "flows_via_aaa": d.via_aaa, "bytes_up": int(d.up), "bytes_down": int(d.down),
                 "first_seen": _iso(d.f), "last_seen": _iso(d.l),
                 "per_day": [{"day": str(r.day), "flows": r.flows, "bytes_up": int(r.up), "bytes_down": int(r.down)}
                             for r in per_day]},
        "destinations": [{"dst_ip": r.ip, "domain": r.domain, "ports": list(r.ports or []), "flows": r.flows,
                          "bytes_up": int(r.up), "bytes_down": int(r.down), "first_seen": _iso(r.f), "last_seen": _iso(r.l),
                          "ti_categories": list(r.cats or []), "geo": geo_of(dict(r._mapping))} for r in dests],
        "threat_intel": {r.category: {"flows": r.flows, "indicators": r.ind} for r in ti},
        "cdr": {"events": len(cdrs), "by_type": by_type, "voice_seconds": voice_s,
                "first": _iso(cdrs[0]["start_time"]) if cdrs else None,
                "last": _iso(cdrs[-1]["start_time"]) if cdrs else None,
                "cells": [{"cell": k, "events": v} for k, v in sorted(cells.items(), key=lambda i: (-i[1], i[0]))][:top_n],
                "contacts": [{**c, "first": _iso(c["first"]), "last": _iso(c["last"])} for c in top_contacts],
                "distinct_contacts": len(contacts)},
        "datasets": plan.geo, "caveat": CAVEAT,
        "notes": ["each source is matched on the given identifier only; flows include AAA-attributed flows",
                  "CDRs are matched on the served side; contacts are the other party (b_number)"],
    }


# ============================================================================ timeline
def _after(key: tuple, cursor: tuple | None, desc: bool) -> bool:
    if cursor is None:
        return True
    return key < cursor if desc else key > cursor


def _event(ts, kind, eid, end=None, **payload) -> dict:
    return {"_key": (ts, RANK[kind], str(eid)), "ts": _iso(ts), "kind": kind, "id": str(eid), "end": _iso(end), **payload}


def timeline(conn: Connection, s: Subject, *, kinds: list[str] | None = None, order: str = "asc", limit: int = 200,
             cursor: str | None = None, with_counts: bool = False, max_days: int = 31, max_limit: int = 1000,
             cdr_source: CdrSource = DEFAULT_SOURCE) -> dict:
    q, key, value, oid = _normalise(conn, s, max_days)
    kinds = sorted(set(kinds or KINDS), key=RANK.get) if kinds else list(KINDS)
    bad = [k for k in kinds if k not in RANK]
    if bad:
        raise SearchError(f"kinds: unknown {bad}; allowed {list(KINDS)}")
    if order not in ("asc", "desc"):
        raise SearchError("order must be 'asc' or 'desc'")
    limit = _limit(limit, max_limit)
    q.update(kinds=kinds, order=order)
    qhash = _query_hash("subscriber_timeline", q)
    cur = None
    if cursor:
        t, packed = _decode_cursor(cursor, qhash)
        rk, _, eid = packed.partition(":")
        if not rk.isdigit():
            raise SearchError("cursor is not valid")
        cur = (t, int(rk), eid)
    desc = order == "desc"
    lo, hi = _bounds(q)
    events: list[dict] = []
    sessions = aaa_sessions(conn, key, value, lo, hi, oid)
    if "aaa_session" in kinds:
        events += [_event(x["acct_start"], "aaa_session", x["id"], x["effective_end"], stop_inferred=x["acct_stop"] is None,
                          session_id=x["session_id"], framed_ip=x["framed_ip"], msisdn=x["msisdn"], imsi=x["imsi"],
                          imei=x["imei"], rat_type=x["rat_type"], nas_ip=x["nas_ip"], operator=x["operator"],
                          ingest_batch_id=str(x["ingest_batch_id"]), source_record_ref=x["source_record_ref"])
                   for x in sessions]
    if "nat_allocation" in kinds:
        events += [_event(n["alloc_start"], "nat_allocation", n["id"], n["alloc_end"], public_ip=n["public_ip"],
                          port_start=n["port_start"], port_end=n["port_end"], private_ip=n["private_ip"],
                          nat_device=n["nat_device"], event_kind=n["event_kind"], aaa_session=str(n["aaa_id"]),
                          ingest_batch_id=str(n["ingest_batch_id"]), source_record_ref=n["source_record_ref"])
                   for n in nat_allocations(conn, sessions, lo, hi)]
    cdrs = cdr_source.served_events(conn, key, value, lo, hi, oid) if "cdr" in kinds else []
    events += [_event(c["start_time"], "cdr", c["id"], c["start_time"] + timedelta(seconds=c["duration_s"]),
                      record_type=c["record_type"], direction=c["direction"], a_msisdn=c["a_msisdn"],
                      b_number=c["b_number"], imsi=c["imsi"], imei=c["imei"], duration_s=c["duration_s"],
                      cell=f"{c['lac'] or ''}-{c['cell_id'] or ''}" if (c["lac"] or c["cell_id"]) else None,
                      ingest_batch_id=c["ingest_batch_id"], source_record_ref=c["source_record_ref"]) for c in cdrs]
    events = [e for e in events if _after(e["_key"], cur, desc)]
    events.sort(key=lambda e: e["_key"], reverse=desc)
    events = events[:limit + 1]

    plan = None
    if "flow" in kinds:
        plan = _plan_flows(conn, FlowSearch(lo, hi, operator=q["operator"], **{key: value}), max_days)
        params = dict(plan.params, n=limit + 1)
        d = "DESC" if desc else "ASC"
        cond = ""
        if cur is not None:
            params.update(c_t=cur[0], c_id=cur[2] if cur[1] == RANK["flow"] else None)
            op = "<" if desc else ">"
            if cur[1] == RANK["flow"]:
                cond = f"WHERE (f.session_start, f.event_id) {op} (:c_t, CAST(:c_id AS uuid))"
            elif (cur[1] < RANK["flow"]) != desc:
                cond = f"WHERE f.session_start {op}= :c_t"
            else:
                cond = f"WHERE f.session_start {op} :c_t"
        rows = conn.execute(text(f"""
            SELECT f.event_id, f.session_start, f.session_end, host(f.subscriber_ip) AS subscriber_ip, f.subscriber_port,
                   host(f.nat_public_ip) AS nat_public_ip, f.nat_public_port, host(f.dst_ip) AS dst_ip, f.dst_port,
                   f.dst_domain, f.protocol, f.bytes_up, f.bytes_down, f.cell_id, f.source_type, f.aaa_id,
                   f.attribution, f.ingest_batch_id, f.source_record_ref
              FROM ({plan.branches(plan.where, False)}) f {cond}
             ORDER BY f.session_start {d}, f.event_id {d} LIMIT :n"""), params).all()
        events += [_event(r.session_start, "flow", r.event_id, r.session_end, subscriber_ip=r.subscriber_ip,
                          subscriber_port=r.subscriber_port, nat_public_ip=r.nat_public_ip, nat_public_port=r.nat_public_port,
                          dst_ip=r.dst_ip, dst_port=r.dst_port, dst_domain=r.dst_domain, protocol=r.protocol,
                          bytes_up=r.bytes_up, bytes_down=r.bytes_down, cell=r.cell_id, source_type=r.source_type,
                          basis="aaa_session" if r.aaa_id else ("flow_record" if r.attribution != "none" else "none"),
                          aaa_session=str(r.aaa_id) if r.aaa_id else None, ingest_batch_id=str(r.ingest_batch_id),
                          source_record_ref=r.source_record_ref) for r in rows]
        events.sort(key=lambda e: e["_key"], reverse=desc)
    has_more = len(events) > limit
    events = events[:limit]
    nxt = None
    if has_more:
        k = events[-1]["_key"]
        nxt = _encode_cursor(qhash, k[0], f"{k[1]}:{k[2]}")
    counts = None
    if with_counts:
        counts = {"aaa_session": len(sessions) if "aaa_session" in kinds else None,
                  "nat_allocation": len(nat_allocations(conn, sessions, lo, hi)) if "nat_allocation" in kinds else None,
                  "cdr": len(cdrs) if "cdr" in kinds else None, "flow": None}
        if plan is not None:
            counts["flow"] = conn.execute(text(f"SELECT count(*) FROM ({plan.branches(plan.where, False)}) f"),
                                          plan.params).scalar_one()
    for e in events:
        del e["_key"]
    return {"query": q, "query_sha256": qhash, "returned": len(events), "next_cursor": nxt, "counts": counts,
            "events": events}


# ============================================================================ CDR ↔ IPDR correlation
def correlate(conn: Connection, s: Subject, *, window_s: int = 60, limit: int = 500, cursor: str | None = None,
              max_days: int = 31, max_limit: int = 1000, cdr_source: CdrSource = DEFAULT_SOURCE) -> dict:
    if not 0 <= window_s <= 900:
        raise SearchError("window_s must be 0-900")
    q, key, value, oid = _normalise(conn, s, max_days)
    limit = _limit(limit, max_limit)
    q["window_s"] = window_s
    qhash = _query_hash("subscriber_correlation", q)
    cur = _decode_cursor(cursor, qhash) if cursor else None
    lo, hi = _bounds(q)
    w = timedelta(seconds=window_s)
    sessions = aaa_sessions(conn, key, value, lo, hi, oid)
    cdrs = cdr_source.served_events(conn, key, value, lo, hi, oid)
    plan = _plan_flows(conn, FlowSearch(lo - w, hi + w, operator=q["operator"], **{key: value}), max_days + 1)
    flows = conn.execute(text(f"SELECT f.event_id, f.session_start, f.cell_id, f.bytes_up, f.bytes_down "
                              f"FROM ({plan.branches(plan.where, False)}) f ORDER BY f.session_start, f.event_id"),
                         plan.params).all()
    starts = [f.session_start for f in flows]
    out, summary = [], {"events": len(cdrs), "with_data_session": 0, "without_data_session": 0,
                        "without_data_session_by_type": {}, "co_location": {}, "device": {}}
    for c in cdrs:
        t = c["start_time"]
        active = [x for x in sessions if session_active(x, t)]
        sess = max(active, key=lambda x: (x["acct_start"], str(x["id"]))) if active else None
        i, j = bisect.bisect_left(starts, t - w), bisect.bisect_right(starts, t + w)
        near = flows[i:j]
        cdr_cell = f"{c['lac']}-{c['cell_id']}" if c["lac"] and c["cell_id"] else None
        with_cell = [f for f in near if f.cell_id]
        nearest = min(with_cell, key=lambda f: (abs((f.session_start - t).total_seconds()), f.session_start,
                                                str(f.event_id))) if with_cell else None
        if cdr_cell is None:
            coloc = "no_cdr_cell"
        elif nearest is None:
            coloc = "no_data"
        else:
            # A flow cell ID is either "LAC-CI" or a globally unique cell ID (SEC-D1: circle-prefixed, e.g. DL-100101).
            coloc = "same_cell" if nearest.cell_id in (cdr_cell, c["cell_id"]) else "different_cell"
        if sess is None or not sess["imei"] or not c["imei"]:
            device = "unknown"
        else:
            device = "match" if sess["imei"] == c["imei"] else "mismatch"
        summary["co_location"][coloc] = summary["co_location"].get(coloc, 0) + 1
        summary["device"][device] = summary["device"].get(device, 0) + 1
        if sess is None:
            summary["without_data_session"] += 1
            k = f"{c['record_type']}_{c['direction']}"
            summary["without_data_session_by_type"][k] = summary["without_data_session_by_type"].get(k, 0) + 1
        else:
            summary["with_data_session"] += 1
        if cur is not None and (t, c["id"]) <= cur:
            continue
        if len(out) <= limit:
            out.append({
                "cdr": {k: c[k] for k in ("id", "record_type", "direction", "a_msisdn", "b_number", "imsi", "imei",
                                          "duration_s", "ingest_batch_id", "source_record_ref")}
                | {"start_time": _iso(t), "cell": cdr_cell},
                "data_session": None if sess is None else {
                    "id": str(sess["id"]), "session_id": sess["session_id"], "framed_ip": sess["framed_ip"],
                    "imei": sess["imei"], "acct_start": _iso(sess["acct_start"]), "effective_end": _iso(sess["effective_end"]),
                    "stop_inferred": sess["acct_stop"] is None},
                "flows_in_window": len(near), "bytes_in_window": int(sum(f.bytes_up + f.bytes_down for f in near)),
                "nearest_flow": None if nearest is None else {
                    "event_id": str(nearest.event_id), "session_start": _iso(nearest.session_start),
                    "cell": nearest.cell_id, "offset_s": round((nearest.session_start - t).total_seconds(), 3)},
                "co_location": coloc, "device": device})
    has_more = len(out) > limit
    out = out[:limit]
    nxt = _encode_cursor(qhash, datetime.fromisoformat(out[-1]["cdr"]["start_time"].replace("Z", "+00:00")),
                         out[-1]["cdr"]["id"]) if has_more else None
    return {"query": q, "query_sha256": qhash, "summary": summary, "returned": len(out), "next_cursor": nxt,
            "events": out,
            "notes": [f"flows within ±{window_s} s; co-location compares the CDR cell (LAC-CI) with the nearest "
                      "flow's cell; AAA sessions carry no cell in the loaded data",
                      "device compares the CDR IMEI with the IMEI of the AAA session active at the CDR time"]}
