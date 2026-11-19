"""Reputation and suspicious-activity queries (IPDR-05, IPDR-06; ARCHITECTURE §6.3).

Part of the ``AnalyticsStore`` swap point (§14.4). Read-only; the API applies authorisation, masking
and auditing.

* ``reputation``: every indicator (current and historical) covering an IP, or equal to a domain or (``*.``
  indicators, SEC-23) a parent of it, with
  feed, snapshot version and SHA-256, confidence, score and validity. Verdict = highest score among
  the *current* indicators.
* ``search_matches``: stored ``ti_match`` hits in a time range, each with the flow, the indicator
  version and ``known_at_time`` (the flow happened inside the indicator's validity window, i.e. the
  destination was already listed then, versus listed only later).
* ``exposure``: per subscriber, the categories contacted (flows, indicators, first/last contact,
  highest score) plus the VPN protocol/port heuristic. Subscribers are identified from the flow
  record or, for flows without identifiers, from the covering AAA session (as in search).

Heuristic ``vpn_protocol`` (ARCHITECTURE §6.3): ESP (50) or GRE (47) flows, or UDP to 1194 (OpenVPN),
51820 (WireGuard), 500/4500 (IKE/IPsec NAT-T). It flags *possible* VPN use independently of feeds;
legitimate services also use these, so it is reported separately from indicator matches.
"""
from __future__ import annotations

import ipaddress
import re
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics.search import (
    AAA_COVERS, SearchError, _decode_cursor, _encode_cursor, _identity, _ip_or_net, _iso, _limit, _operator_id,
    _query_hash, _time_range,
)
from app.ipdr.models.intel import TI_CATEGORIES

VPN_RULE = "(f.protocol IN (47, 50) OR (f.protocol = 17 AND f.dst_port IN (500, 1194, 4500, 51820)))"
VPN_RULE_TEXT = "ESP/GRE, or UDP to 500, 1194, 4500 or 51820"


def level(score: int | None) -> str:
    if not score:
        return "none"
    return "high" if score >= 70 else "medium" if score >= 40 else "low"


# ============================================================================ reputation
def reputation(conn: Connection, value: str, at: datetime | None = None) -> dict:
    v = (value or "").strip()
    try:
        ip = str(ipaddress.ip_address(v))
        cond, params, kind = "i.ip_network >>= CAST(:v AS inet)", {"v": ip}, "ip"
        v = ip
    except ValueError:
        d = v.lower().rstrip(".")
        if not re.fullmatch(r"[a-z0-9_-]+(\.[a-z0-9_-]+)+", d) or len(d) > 253:
            raise SearchError("value must be an IP address or a domain name") from None
        cond, params, kind, v = ("(i.domain = :v OR (i.match_subdomains AND right(:v, length(i.domain) + 1) = '.' || i.domain))",
                                 {"v": d}, "domain", d)
    if at is not None and at.tzinfo is None:
        raise SearchError("at must include a UTC offset")
    rows = conn.execute(text(f"""
        SELECT i.id, i.indicator_type, CAST(i.ip_network AS text) AS ip_network,
               CASE WHEN i.match_subdomains THEN '*.' || i.domain ELSE i.domain END AS domain, i.category, i.confidence,
               i.score, i.first_seen, i.valid_from, i.valid_to, i.description, s.feed, s.version_label,
               s.sha256 AS snapshot_sha256, s.retrieved_at,
               (SELECT count(*) FROM ti_match m WHERE m.indicator_id = i.id) AS matched_flows
          FROM ti_indicator i JOIN ti_feed_snapshot s ON s.id = i.snapshot_id
         WHERE {cond} ORDER BY i.valid_to IS NOT NULL, i.score DESC, s.retrieved_at DESC, i.id"""), params).all()
    hits = [{"indicator_id": r.id, "indicator_type": r.indicator_type, "indicator": r.ip_network or r.domain,
             "category": r.category, "confidence": r.confidence, "score": r.score, "first_seen": _iso(r.first_seen),
             "valid_from": _iso(r.valid_from), "valid_to": _iso(r.valid_to), "current": r.valid_to is None,
             "description": r.description, "feed": r.feed, "version_label": r.version_label,
             "snapshot_sha256": r.snapshot_sha256, "retrieved_at": _iso(r.retrieved_at),
             "matched_flows": r.matched_flows,
             "listed_at": None if at is None else (r.valid_from <= at and (r.valid_to is None or at < r.valid_to))}
            for r in rows]
    current = [h for h in hits if h["current"]]
    best = max((h["score"] for h in current), default=0)
    out = {"value": v, "value_type": kind, "score": best, "level": level(best),
           "categories": sorted({h["category"] for h in current}), "current": current,
           "history": [h for h in hits if not h["current"]]}
    if at is not None:
        listed = [h for h in hits if h["listed_at"]]
        out["at"] = _iso(at)
        out["listed_at_time"] = bool(listed)
        out["score_at_time"] = max((h["score"] for h in listed), default=0)
    return out


# ============================================================================ shared match base
@dataclass
class MatchSearch:
    time_from: datetime
    time_to: datetime
    operator: str | None = None
    categories: list[str] | None = None
    feeds: list[str] | None = None
    min_score: int | None = None
    known_at_time_only: bool = False
    dst_ip: str | None = None
    msisdn: str | None = None
    imsi: str | None = None
    order: str = "asc"


def _normalise(s: MatchSearch, max_days: int) -> dict:
    lo, hi = _time_range(s.time_from, s.time_to, max_days)
    cats = sorted(set(s.categories or []))
    bad = [c for c in cats if c not in TI_CATEGORIES]
    if bad:
        raise SearchError(f"categories: unknown {bad}; allowed {list(TI_CATEGORIES)}")
    if s.min_score is not None and not 0 <= s.min_score <= 100:
        raise SearchError("min_score must be 0-100")
    if s.order not in ("asc", "desc"):
        raise SearchError("order must be 'asc' or 'desc'")
    ident = {k: _identity(k, getattr(s, k)) for k in ("msisdn", "imsi")}
    if all(ident.values()):
        raise SearchError("give at most one of msisdn, imsi")
    dst = _ip_or_net(s.dst_ip, "dst_ip")
    return {"time_from": _iso(lo), "time_to": _iso(hi), "operator": s.operator or None, "categories": cats or None,
            "feeds": sorted(set(s.feeds or [])) or None, "min_score": s.min_score,
            "known_at_time_only": bool(s.known_at_time_only), "dst_ip": dst[0] if dst else None, **ident,
            "order": s.order}


def _base(conn: Connection, q: dict, params: dict) -> str:
    """CTE ``e``: matches in range joined to flow, indicator and snapshot, with the effective identity."""
    params.update(t_from=datetime.fromisoformat(q["time_from"].replace("Z", "+00:00")),
                  t_to=datetime.fromisoformat(q["time_to"].replace("Z", "+00:00")))
    where = ["m.session_start >= :t_from", "m.session_start < :t_to",
             "f.session_start >= :t_from", "f.session_start < :t_to"]
    oid = _operator_id(conn, q["operator"])
    if oid is not None:
        params["op"] = oid
        where.append("f.operator_id = :op")
    if q["categories"]:
        params["cats"] = q["categories"]
        where.append("m.category = ANY(:cats)")
    if q["feeds"]:
        params["feeds"] = q["feeds"]
        where.append("s.feed = ANY(:feeds)")
    if q["min_score"] is not None:
        params["min_score"] = q["min_score"]
        where.append("i.score >= :min_score")
    if q["dst_ip"]:
        params["dst"] = q["dst_ip"]
        where.append("f.dst_ip <<= CAST(:dst AS inet)")
    known = "(f.session_start >= i.valid_from AND (i.valid_to IS NULL OR f.session_start < i.valid_to))"
    if q["known_at_time_only"]:
        where.append(known)
    ident = ""
    for k in ("msisdn", "imsi"):
        if q.get(k):
            params["ident"] = q[k]
            ident = f"WHERE coalesce(x.{k}, x.aaa_{k}) = :ident"
    return f"""
e AS (
  SELECT x.* FROM (
    SELECT m.id AS match_id, m.match_mode, m.matched_on, m.matched_at, m.category, {known} AS known_at_time,
           f.event_id, f.session_start, f.session_end, f.operator_id, f.subscriber_ip, f.subscriber_port,
           f.nat_public_ip, f.nat_public_port, f.dst_ip, f.dst_port, f.dst_domain, f.protocol, f.bytes_up,
           f.bytes_down, f.source_type, f.source_record_ref, f.ingest_batch_id, f.attribution,
           f.msisdn, f.imsi, f.imei,
           i.id AS indicator_id, i.indicator_type, CAST(i.ip_network AS text) AS ip_network,
           CASE WHEN i.match_subdomains THEN '*.' || i.domain ELSE i.domain END AS domain, i.confidence,
           i.score, i.first_seen, i.valid_from, i.valid_to, s.feed, s.version_label, s.sha256 AS snapshot_sha256,
           a.id AS aaa_id, a.session_id AS aaa_session_id, a.msisdn AS aaa_msisdn, a.imsi AS aaa_imsi,
           a.imei AS aaa_imei
      FROM ti_match m
      JOIN ipdr_flow f ON f.event_id = m.event_id AND f.session_start = m.session_start
      JOIN ti_indicator i ON i.id = m.indicator_id
      JOIN ti_feed_snapshot s ON s.id = i.snapshot_id
      LEFT JOIN LATERAL (
        SELECT a.* FROM aaa_session a
         WHERE f.attribution = 'none' AND {AAA_COVERS.format(f='f')}
         ORDER BY a.acct_start DESC LIMIT 1) a ON true
     WHERE {' AND '.join(where)}
  ) x {ident}
)"""


# ============================================================================ matches
@dataclass
class Page:
    query: dict
    query_sha256: str
    rows: list[dict]
    next_cursor: str | None
    total: int | None = None
    notes: list[str] = field(default_factory=list)


def search_matches(conn: Connection, s: MatchSearch, *, limit: int = 100, cursor: str | None = None,
                   with_total: bool = False, max_days: int = 31, max_limit: int = 1000) -> Page:
    q = _normalise(s, max_days)
    limit = _limit(limit, max_limit)
    qhash = _query_hash("ti_matches", q)
    after = _decode_cursor(cursor, qhash)
    params: dict = {"n": limit + 1}
    cte = _base(conn, q, params)
    desc = q["order"] == "desc"
    d = "DESC" if desc else "ASC"
    page_where = ""
    if after:
        params["c_t"], params["c_id"] = after[0], int(after[1])
        page_where = f"WHERE (e.session_start, e.match_id) {'<' if desc else '>'} (:c_t, :c_id)"
    rows = [dict(r._mapping) for r in conn.execute(text(
        f"WITH {cte} SELECT e.*, o.code AS operator FROM e JOIN operators o ON o.id = e.operator_id {page_where} "
        f"ORDER BY e.session_start {d}, e.match_id {d} LIMIT :n"), params)]
    total = conn.execute(text(f"WITH {cte} SELECT count(*) FROM e"), params).scalar_one() if with_total else None
    has_more = len(rows) > limit
    rows = rows[:limit]
    nxt = _encode_cursor(qhash, rows[-1]["session_start"], rows[-1]["match_id"]) if has_more else None
    return Page(q, qhash, [_match_row(r) for r in rows], nxt, total)


def _identity_of(r: dict) -> dict:
    if r["aaa_id"] is not None:
        return {"basis": "aaa_session", "msisdn": r["aaa_msisdn"], "imsi": r["aaa_imsi"], "imei": r["aaa_imei"],
                "aaa_session_id": r["aaa_session_id"]}
    if r["attribution"] != "none":
        return {"basis": "flow_record", "msisdn": r["msisdn"], "imsi": r["imsi"], "imei": r["imei"],
                "aaa_session_id": None}
    return {"basis": "none", "msisdn": None, "imsi": None, "imei": None, "aaa_session_id": None}


def _match_row(r: dict) -> dict:
    return {
        "match_id": r["match_id"], "match_mode": r["match_mode"], "matched_on": r["matched_on"],
        "matched_at": _iso(r["matched_at"]), "category": r["category"], "known_at_time": r["known_at_time"],
        "flow": {"event_id": str(r["event_id"]), "operator": r["operator"], "source_type": r["source_type"],
                 "session_start": _iso(r["session_start"]), "session_end": _iso(r["session_end"]),
                 "subscriber_ip": str(r["subscriber_ip"]).split("/")[0], "subscriber_port": r["subscriber_port"],
                 "nat_public_ip": None if r["nat_public_ip"] is None else str(r["nat_public_ip"]).split("/")[0],
                 "nat_public_port": r["nat_public_port"], "dst_ip": str(r["dst_ip"]).split("/")[0],
                 "dst_port": r["dst_port"], "dst_domain": r["dst_domain"], "protocol": r["protocol"],
                 "bytes_up": r["bytes_up"], "bytes_down": r["bytes_down"],
                 "ingest_batch_id": str(r["ingest_batch_id"]), "source_record_ref": r["source_record_ref"]},
        "identity": _identity_of(r),
        "indicator": {"id": r["indicator_id"], "type": r["indicator_type"], "value": r["ip_network"] or r["domain"],
                      "confidence": r["confidence"], "score": r["score"], "first_seen": _iso(r["first_seen"]),
                      "valid_from": _iso(r["valid_from"]), "valid_to": _iso(r["valid_to"]), "feed": r["feed"],
                      "version_label": r["version_label"], "snapshot_sha256": r["snapshot_sha256"]},
    }


# ============================================================================ exposure
def exposure(conn: Connection, s: MatchSearch, *, max_days: int = 31, limit: int = 100) -> dict:
    """Per-subscriber summary of indicator categories contacted and the VPN heuristic."""
    q = _normalise(s, max_days)
    if not 1 <= limit <= 1000:
        raise SearchError("limit must be 1-1000")
    qhash = _query_hash("ti_exposure", q)
    params: dict = {}
    cte = _base(conn, q, params)
    subj = """coalesce(e.msisdn, e.aaa_msisdn) AS msisdn, coalesce(e.imsi, e.aaa_imsi) AS imsi,
              CASE WHEN coalesce(e.msisdn, e.aaa_msisdn, e.imsi, e.aaa_imsi) IS NULL THEN host(e.subscriber_ip) END
                AS unattributed_ip"""
    cats = conn.execute(text(f"""
        WITH {cte}
        SELECT {subj}, e.category, count(DISTINCT e.event_id) AS flows, count(DISTINCT e.indicator_id) AS indicators,
               count(DISTINCT e.event_id) FILTER (WHERE e.known_at_time) AS flows_known_at_time,
               min(e.session_start) AS first_contact, max(e.session_start) AS last_contact, max(e.score) AS max_score,
               array_agg(DISTINCT e.feed ORDER BY e.feed) AS feeds,
               array_agg(DISTINCT coalesce(e.ip_network, e.domain) ORDER BY coalesce(e.ip_network, e.domain)) AS ind_values
          FROM e GROUP BY 1, 2, 3, e.category"""), params).all()

    # Heuristic over all flows in range (not only matched ones), with the same identity attribution.
    hp = {k: v for k, v in params.items() if k in ("t_from", "t_to", "op", "dst", "ident")}
    hwhere = ["f.session_start >= :t_from", "f.session_start < :t_to", VPN_RULE]
    if "op" in hp:
        hwhere.append("f.operator_id = :op")
    if "dst" in hp:
        hwhere.append("f.dst_ip <<= CAST(:dst AS inet)")
    hfilter = ""
    for k in ("msisdn", "imsi"):
        if q.get(k):
            hfilter = f"WHERE coalesce(h.{k}, h.aaa_{k}) = :ident"
    heur = conn.execute(text(f"""
        WITH h AS (
          SELECT f.event_id, f.session_start, f.subscriber_ip, f.dst_ip, f.dst_port, f.protocol, f.msisdn, f.imsi,
                 a.msisdn AS aaa_msisdn, a.imsi AS aaa_imsi
            FROM ipdr_flow f
            LEFT JOIN LATERAL (SELECT a.* FROM aaa_session a WHERE f.attribution = 'none' AND {AAA_COVERS.format(f='f')}
                                ORDER BY a.acct_start DESC LIMIT 1) a ON true
           WHERE {' AND '.join(hwhere)})
        SELECT {subj.replace('e.', 'h.')}, count(*) AS flows, min(h.session_start) AS first_contact,
               max(h.session_start) AS last_contact,
               array_agg(DISTINCT host(h.dst_ip) || ':' || coalesce(h.dst_port::text, '-') || '/' || h.protocol) AS endpoints
          FROM h {hfilter} GROUP BY 1, 2, 3"""), hp).all() if not q["categories"] and not q["feeds"] \
        and q["min_score"] is None and not q["known_at_time_only"] else []

    subjects: dict[tuple, dict] = {}

    def subject(r) -> dict:
        key = (r.msisdn, r.imsi, r.unattributed_ip)
        if key not in subjects:
            subjects[key] = {"msisdn": r.msisdn, "imsi": r.imsi, "subscriber_ip": r.unattributed_ip,
                             "attributed": r.unattributed_ip is None, "max_score": 0, "categories": {},
                             "heuristics": {}}
        return subjects[key]

    for r in cats:
        sj = subject(r)
        sj["categories"][r.category] = {"flows": r.flows, "indicators": r.indicators,
                                        "flows_known_at_time": r.flows_known_at_time,
                                        "first_contact": _iso(r.first_contact), "last_contact": _iso(r.last_contact),
                                        "max_score": r.max_score, "feeds": list(r.feeds), "indicator_values": list(r.ind_values)}
        sj["max_score"] = max(sj["max_score"], r.max_score)
    for r in heur:
        subject(r)["heuristics"]["vpn_protocol"] = {"flows": r.flows, "first_contact": _iso(r.first_contact),
                                                    "last_contact": _iso(r.last_contact),
                                                    "endpoints": sorted(r.endpoints), "rule": VPN_RULE_TEXT}
    ranked = sorted(subjects.values(), key=lambda x: (-x["max_score"], -sum(c["flows"] for c in x["categories"].values()),
                                                      x["msisdn"] or x["imsi"] or x["subscriber_ip"] or ""))
    for x in ranked:
        x["level"] = level(x["max_score"])
    return {"query": q, "query_sha256": qhash, "subject_count": len(ranked), "truncated": len(ranked) > limit,
            "subjects": ranked[:limit],
            "notes": ["indicator matches use the feed version stored with each match; known_at_time = the flow "
                      "happened while the indicator was listed",
                      f"vpn_protocol is a heuristic ({VPN_RULE_TEXT}), shown only when no indicator filter is set"]}


# ============================================================================ alerts (SEC-23)
@dataclass
class AlertSearch:
    detected_from: datetime
    detected_to: datetime
    categories: list[str] | None = None
    feeds: list[str] | None = None
    min_score: int | None = None


def alerts(conn: Connection, s: AlertSearch, *, max_days: int = 31, limit: int = 200) -> dict:
    """Threat-intel hits by **detection time** (``ti_match.matched_at``), newest first, one row per indicator ×
    subscriber: real-time hits of newly ingested flows and retro hits found when a feed snapshot was
    loaded (those can concern older flows; ``known_at_time`` tells whether the flow happened while it was listed)."""
    lo, hi = _time_range(s.detected_from, s.detected_to, max_days)
    cats = sorted(set(s.categories or []))
    bad = [c for c in cats if c not in TI_CATEGORIES]
    if bad:
        raise SearchError(f"categories: unknown {bad}; allowed {list(TI_CATEGORIES)}")
    if s.min_score is not None and not 0 <= s.min_score <= 100:
        raise SearchError("min_score must be 0-100")
    if not 1 <= limit <= 1000:
        raise SearchError("limit must be 1-1000")
    q = {"detected_from": _iso(lo), "detected_to": _iso(hi), "categories": cats or None,
         "feeds": sorted(set(s.feeds or [])) or None, "min_score": s.min_score}
    params: dict = {"lo": lo, "hi": hi, "n": limit + 1}
    where = ["m.matched_at >= :lo", "m.matched_at < :hi"]
    if cats:
        params["cats"] = cats
        where.append("m.category = ANY(:cats)")
    if q["feeds"]:
        params["feeds"] = q["feeds"]
        where.append("s.feed = ANY(:feeds)")
    if s.min_score is not None:
        params["min_score"] = s.min_score
        where.append("i.score >= :min_score")
    rows = conn.execute(text(f"""
        WITH e AS (
          SELECT m.matched_at, m.match_mode, m.category, f.event_id, f.session_start, f.dst_ip, f.dst_port,
                 coalesce(CASE WHEN i.indicator_type = 'ip' THEN host(i.ip_network) ELSE CAST(i.ip_network AS text) END,
                          CASE WHEN i.match_subdomains THEN '*.' || i.domain ELSE i.domain END) AS indicator, i.score, s.feed,
                 (f.session_start >= i.valid_from AND (i.valid_to IS NULL OR f.session_start < i.valid_to)) AS known,
                 coalesce(f.msisdn, a.msisdn) AS msisdn, coalesce(f.imsi, a.imsi) AS imsi,
                 CASE WHEN coalesce(f.msisdn, a.msisdn, f.imsi, a.imsi) IS NULL THEN host(f.subscriber_ip) END AS uip
            FROM ti_match m
            JOIN ipdr_flow f ON f.event_id = m.event_id AND f.session_start = m.session_start
            JOIN ti_indicator i ON i.id = m.indicator_id
            JOIN ti_feed_snapshot s ON s.id = i.snapshot_id
            LEFT JOIN LATERAL (SELECT a.* FROM aaa_session a WHERE f.attribution = 'none' AND {AAA_COVERS.format(f='f')}
                                ORDER BY a.acct_start DESC LIMIT 1) a ON true
           WHERE {' AND '.join(where)})
        SELECT indicator, feed, category, msisdn, imsi, uip, count(DISTINCT event_id) AS flows, max(score) AS score,
               min(session_start) AS first_flow, max(session_start) AS last_flow, max(matched_at) AS last_detected,
               min(matched_at) AS first_detected, bool_or(known) AS known_at_time,
               array_agg(DISTINCT match_mode ORDER BY match_mode) AS modes,
               (array_agg(host(dst_ip) || coalesce(':' || dst_port::text, '') ORDER BY session_start DESC))[1] AS last_dst
          FROM e GROUP BY indicator, feed, category, msisdn, imsi, uip
         ORDER BY max(matched_at) DESC, max(score) DESC, indicator, msisdn NULLS LAST, imsi NULLS LAST, uip NULLS LAST
         LIMIT :n"""), params).all()
    out = [{"indicator": r.indicator, "feed": r.feed, "category": r.category,
            "score": r.score, "level": level(r.score), "msisdn": r.msisdn, "imsi": r.imsi, "subscriber_ip": r.uip,
            "flows": r.flows, "first_flow": _iso(r.first_flow), "last_flow": _iso(r.last_flow),
            "first_detected": _iso(r.first_detected), "last_detected": _iso(r.last_detected),
            "known_at_time": r.known_at_time, "modes": list(r.modes), "last_destination": r.last_dst}
           for r in rows[:limit]]
    return {"query": q, "query_sha256": _query_hash("ti_alerts", q), "returned": len(out),
            "truncated": len(rows) > limit, "alerts": out}
