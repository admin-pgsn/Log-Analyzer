"""Export sources: run an existing query to completion and flatten it into rows (SEC-13).

Each source reuses the analytics function behind the corresponding API (search, NAT resolution,
subscriber timeline, TI matches, anomalies), so an export contains exactly what the screen/API shows.
It pages through all results up to ``max_rows`` (more is an error: narrow the query) and returns:

* ``columns`` (all columns, in order) and ``pdf_columns`` (the subset that fits a PDF page);
* ``rows`` as flat dicts. Identity columns use the masking field names (``msisdn``, ``imsi``, ``imei``,
  ``subscriber_ip``, ``framed_ip``, ``private_ip``, ``a_msisdn``, ``b_number``), so the export applies
  the same masking as the screen;
* ``query``: the normalised query; ``batches``: the ingest batches cited by the rows (for the custody
  report); ``datasets``: the dataset versions behind the results (GeoIP, TI snapshots, anomaly model).
"""
from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics import intel as I
from app.ipdr.analytics import search as S
from app.ipdr.analytics import subscriber as SUB
from app.ipdr.analytics.nat import Query as NatQuery
from app.ipdr.analytics.nat import ResolveError, resolve
from app.ipdr.analytics.search import SearchError, _iso


class ExportError(ValueError):
    pass


@dataclass
class ExportData:
    source_type: str
    columns: list[str]
    pdf_columns: list[str]
    rows: list[dict]
    query: dict
    batches: set[str] = field(default_factory=set)
    datasets: dict = field(default_factory=dict)
    report: dict | None = None            # E18: source "case_report" (app.exports.report), sections instead of rows


def _ts(v) -> datetime:
    if isinstance(v, datetime):
        return v
    try:
        return datetime.fromisoformat(str(v).replace("Z", "+00:00"))
    except ValueError:
        raise ExportError(f"not an ISO-8601 time: {v!r}") from None


def _pages(fetch, max_rows: int) -> list:
    out, cursor = [], None
    while True:
        page_rows, cursor = fetch(cursor)
        out += page_rows
        if len(out) > max_rows:
            raise ExportError(f"the query returns more than {max_rows} rows; narrow it (time range or filters)")
        if not cursor:
            return out


def _known(params: dict, allowed: set[str]) -> dict:
    bad = sorted(set(params) - allowed)
    if bad:
        raise ExportError(f"unknown parameters {bad}; allowed {sorted(allowed)}")
    return params


# ============================================================================ flows / AAA / CDR (SEC-08)
FLOW_COLUMNS = ["session_start", "session_end", "operator", "source_type", "subscriber_ip", "subscriber_port",
                "nat_public_ip", "nat_public_port", "dst_ip", "dst_port", "dst_domain", "protocol", "bytes_up",
                "bytes_down", "msisdn", "imsi", "imei", "identity_basis", "aaa_session_id", "geo_country", "geo_city",
                "geo_asn", "event_id", "ingest_batch_id", "source_record_ref"]
FLOW_PDF = ["session_start", "subscriber_ip", "nat_public_ip", "nat_public_port", "dst_ip", "dst_port", "dst_domain",
            "protocol", "bytes_up", "bytes_down", "msisdn", "identity_basis", "geo_country", "source_record_ref"]


def flows(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    fields = set(S.FlowSearch.__dataclass_fields__)
    spec = S.FlowSearch(**{**_known(p, fields), "time_from": _ts(p.get("time_from")), "time_to": _ts(p.get("time_to"))})

    def fetch(cur):
        pg = S.search_flows(conn, spec, limit=1000, cursor=cur, max_days=max_days, max_limit=1000)
        fetch.q = pg.query
        return pg.rows, pg.next_cursor

    rows, batches = [], set()
    for r in _pages(fetch, max_rows):
        ident, geo = r["identity"], r.get("geo") or {}
        rows.append({**{k: r.get(k) for k in FLOW_COLUMNS if k in r}, "msisdn": ident["msisdn"], "imsi": ident["imsi"],
                     "imei": ident["imei"], "identity_basis": ident["basis"],
                     "aaa_session_id": (ident["aaa_session"] or {}).get("session_id"), "geo_country": geo.get("country"),
                     "geo_city": geo.get("city"), "geo_asn": geo.get("asn")})
        batches.add(r["ingest_batch_id"])
        if ident["aaa_session"]:
            batches.add(ident["aaa_session"]["ingest_batch_id"])
    q = getattr(fetch, "q", S._flow_query(spec, max_days))
    return ExportData("flows", FLOW_COLUMNS, FLOW_PDF, rows, q, batches,
                      {"geo_city_version_id": q.get("geo_city_version_id"), "geo_asn_version_id": q.get("geo_asn_version_id")})


AAA_COLUMNS = ["acct_start", "acct_stop", "effective_end", "stop_inferred", "operator", "framed_ip", "msisdn", "imsi",
               "imei", "imeisv", "session_id", "nas_ip", "rat_type", "cell_id", "realm", "id", "ingest_batch_id",
               "source_record_ref"]
AAA_PDF = ["acct_start", "acct_stop", "effective_end", "framed_ip", "msisdn", "imsi", "imei", "session_id", "rat_type",
           "source_record_ref"]


def aaa_sessions(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    spec = S.AaaSearch(**{**_known(p, set(S.AaaSearch.__dataclass_fields__)),
                          "time_from": _ts(p.get("time_from")), "time_to": _ts(p.get("time_to"))})

    def fetch(cur):
        pg = S.search_aaa(conn, spec, limit=1000, cursor=cur, max_days=max_days, max_limit=1000)
        fetch.q = pg.query
        return pg.rows, pg.next_cursor

    rows = _pages(fetch, max_rows)
    return ExportData("aaa_sessions", AAA_COLUMNS, AAA_PDF, [{k: r.get(k) for k in AAA_COLUMNS} for r in rows],
                      fetch.q, {r["ingest_batch_id"] for r in rows})


CDR_COLUMNS = ["start_time", "operator", "record_type", "direction", "a_msisdn", "b_number", "imsi", "imei",
               "duration_s", "lac", "cell_id", "id", "ingest_batch_id", "source_record_ref"]
CDR_PDF = ["start_time", "record_type", "direction", "a_msisdn", "b_number", "imsi", "imei", "duration_s", "lac",
           "cell_id", "source_record_ref"]


def cdrs(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    spec = S.CdrSearch(**{**_known(p, set(S.CdrSearch.__dataclass_fields__)),
                          "time_from": _ts(p.get("time_from")), "time_to": _ts(p.get("time_to"))})

    def fetch(cur):
        pg = S.search_cdr(conn, spec, limit=1000, cursor=cur, max_days=max_days, max_limit=1000)
        fetch.q = pg.query
        return pg.rows, pg.next_cursor

    rows = _pages(fetch, max_rows)
    return ExportData("cdrs", CDR_COLUMNS, CDR_PDF, [{k: r.get(k) for k in CDR_COLUMNS} for r in rows], fetch.q,
                      {r["ingest_batch_id"] for r in rows})


# ============================================================================ NAT resolution (SEC-07)
NAT_COLUMNS = ["item", "public_ip", "port", "timestamp", "tolerance_s", "status", "subscriber_count", "rank",
               "confidence", "factors", "msisdn", "imsi", "imei", "private_ip", "nat_device", "port_start", "port_end",
               "alloc_start", "alloc_end", "aaa_session_id", "acct_start", "acct_stop", "nat_source_record_ref",
               "aaa_source_record_ref", "error"]
NAT_PDF = ["item", "public_ip", "port", "timestamp", "status", "rank", "confidence", "factors", "msisdn", "private_ip",
           "aaa_session_id", "nat_source_record_ref"]


def nat_resolution(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    _known(p, {"items"})
    items = p.get("items")
    if not isinstance(items, list) or not 1 <= len(items) <= 1000:
        raise ExportError("items must be a list of 1-1000 lookups {public_ip, port?, timestamp, tolerance_s?, operator?}")
    rows, batches, norm_items = [], set(), []
    for i, it in enumerate(items):
        if not isinstance(it, dict):
            raise ExportError(f"item {i} is not an object")
        _known(it, {"public_ip", "port", "timestamp", "tolerance_s", "protocol", "operator"})
        try:
            res = resolve(conn, NatQuery(str(it.get("public_ip", "")), it.get("port"), _ts(it.get("timestamp")),
                                         it.get("tolerance_s"), it.get("protocol"), it.get("operator")))
        except (ResolveError, ExportError) as exc:
            rows.append({"item": i, "public_ip": it.get("public_ip"), "port": it.get("port"),
                         "timestamp": str(it.get("timestamp")), "status": "error", "error": str(exc)})
            norm_items.append({"public_ip": it.get("public_ip"), "error": str(exc)})
            continue
        qd = res.query
        norm_items.append({"public_ip": qd["public_ip"], "port": qd["port"], "timestamp": _iso(qd["timestamp"]),
                           "tolerance_s": str(qd["tolerance_s"]), "operator": qd["operator"]})
        base = {"item": i, "public_ip": qd["public_ip"], "port": qd["port"], "timestamp": _iso(qd["timestamp"]),
                "tolerance_s": qd["tolerance_s"], "status": res.status, "subscriber_count": res.subscriber_count}
        if not res.candidates:
            rows.append(base)
        for c in res.candidates:
            aaa = c.aaa or {}
            rows.append({**base, "rank": c.rank, "confidence": c.confidence, "factors": ",".join(c.factors),
                         "msisdn": c.subscriber["msisdn"], "imsi": c.subscriber["imsi"], "imei": c.subscriber["imei"],
                         "private_ip": c.subscriber["private_ip"], "nat_device": c.nat["nat_device"],
                         "port_start": c.nat["port_start"], "port_end": c.nat["port_end"],
                         "alloc_start": _iso(c.nat["alloc_start"]), "alloc_end": _iso(c.nat["alloc_end"]),
                         "aaa_session_id": aaa.get("session_id"), "acct_start": _iso(aaa.get("acct_start")),
                         "acct_stop": _iso(aaa.get("acct_stop")), "nat_source_record_ref": c.nat["source_record_ref"],
                         "aaa_source_record_ref": aaa.get("source_record_ref")})
            batches.add(c.nat["ingest_batch_id"])
            if aaa:
                batches.add(aaa["ingest_batch_id"])
        if len(rows) > max_rows:
            raise ExportError(f"the lookups produce more than {max_rows} rows")
    return ExportData("nat_resolution", NAT_COLUMNS, NAT_PDF, rows, {"items": norm_items}, batches)


# ============================================================================ subscriber timeline (SEC-11)
TIMELINE_COLUMNS = ["ts", "end", "kind", "id", "operator", "session_id", "framed_ip", "msisdn", "imsi", "imei",
                    "rat_type", "public_ip", "port_start", "port_end", "private_ip", "record_type", "direction",
                    "a_msisdn", "b_number", "duration_s", "cell", "subscriber_ip", "nat_public_ip", "nat_public_port",
                    "dst_ip", "dst_port", "dst_domain", "protocol", "bytes_up", "bytes_down", "basis",
                    "ingest_batch_id", "source_record_ref"]
TIMELINE_PDF = ["ts", "end", "kind", "framed_ip", "msisdn", "public_ip", "b_number", "duration_s", "dst_ip", "dst_port",
                "dst_domain", "bytes_up", "bytes_down", "source_record_ref"]


def subscriber_timeline(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    _known(p, {"time_from", "time_to", "msisdn", "imsi", "imei", "operator", "kinds"})
    subj = SUB.Subject(_ts(p.get("time_from")), _ts(p.get("time_to")), p.get("msisdn"), p.get("imsi"), p.get("imei"),
                       p.get("operator"))

    def fetch(cur):
        pg = SUB.timeline(conn, subj, kinds=p.get("kinds"), limit=1000, cursor=cur, max_days=max_days, max_limit=1000)
        fetch.q = pg["query"]
        return pg["events"], pg["next_cursor"]

    events = _pages(fetch, max_rows)
    return ExportData("subscriber_timeline", TIMELINE_COLUMNS, TIMELINE_PDF,
                      [{k: e.get(k) for k in TIMELINE_COLUMNS} for e in events], fetch.q,
                      {e["ingest_batch_id"] for e in events if e.get("ingest_batch_id")})


# ============================================================================ TI matches (SEC-09)
TI_COLUMNS = ["session_start", "category", "known_at_time", "match_mode", "matched_on", "indicator", "indicator_type",
              "confidence", "score", "feed", "version_label", "snapshot_sha256", "dst_ip", "dst_port", "dst_domain",
              "subscriber_ip", "msisdn", "imsi", "imei", "identity_basis", "event_id", "ingest_batch_id",
              "source_record_ref"]
TI_PDF = ["session_start", "category", "known_at_time", "indicator", "score", "feed", "version_label", "dst_ip",
          "dst_port", "dst_domain", "msisdn", "identity_basis", "source_record_ref"]


def ti_matches(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    spec = I.MatchSearch(**{**_known(p, set(I.MatchSearch.__dataclass_fields__)),
                            "time_from": _ts(p.get("time_from")), "time_to": _ts(p.get("time_to"))})

    def fetch(cur):
        pg = I.search_matches(conn, spec, limit=1000, cursor=cur, max_days=max_days, max_limit=1000)
        fetch.q = pg.query
        return pg.rows, pg.next_cursor

    rows, batches, snaps = [], set(), {}
    for r in _pages(fetch, max_rows):
        f, ind, ident = r["flow"], r["indicator"], r["identity"]
        rows.append({"session_start": f["session_start"], "category": r["category"], "known_at_time": r["known_at_time"],
                     "match_mode": r["match_mode"], "matched_on": r["matched_on"], "indicator": ind["value"],
                     "indicator_type": ind["type"], "confidence": ind["confidence"], "score": ind["score"],
                     "feed": ind["feed"], "version_label": ind["version_label"], "snapshot_sha256": ind["snapshot_sha256"],
                     "dst_ip": f["dst_ip"], "dst_port": f["dst_port"], "dst_domain": f["dst_domain"],
                     "subscriber_ip": f["subscriber_ip"], "msisdn": ident["msisdn"], "imsi": ident["imsi"],
                     "imei": ident["imei"], "identity_basis": ident["basis"], "event_id": f["event_id"],
                     "ingest_batch_id": f["ingest_batch_id"], "source_record_ref": f["source_record_ref"]})
        batches.add(f["ingest_batch_id"])
        snaps[(ind["feed"], ind["version_label"])] = ind["snapshot_sha256"]
    return ExportData("ti_matches", TI_COLUMNS, TI_PDF, rows, fetch.q, batches,
                      {"ti_snapshots": [{"feed": k[0], "version_label": k[1], "sha256": v} for k, v in sorted(snaps.items())]})


# ============================================================================ anomalies (SEC-12)
ANOMALY_COLUMNS = ["window_start", "window_end", "detector", "model_version", "score", "status", "subject_type",
                   "msisdn", "imsi", "subscriber_ip", "feature", "observed", "baseline_median", "baseline_mad",
                   "robust_z", "explanation", "run_id", "id"]
ANOMALY_PDF = ["window_start", "window_end", "detector", "score", "status", "msisdn", "feature", "observed",
               "baseline_median", "explanation"]


def anomalies(conn: Connection, p: dict, max_rows: int, max_days: int) -> ExportData:
    _known(p, {"time_from", "time_to", "detectors", "statuses", "min_score", "msisdn", "imsi", "subscriber_ip"})
    try:
        lo, hi = S._time_range(_ts(p.get("time_from")), _ts(p.get("time_to")), max_days)
        subj = [(k, v) for k, v in (("msisdn", S._identity("msisdn", p.get("msisdn"))),
                                    ("imsi", S._identity("imsi", p.get("imsi"))),
                                    ("subscriber_ip", (S._ip_or_net(p.get("subscriber_ip"), "subscriber_ip") or (None,))[0]))
                if v]
    except SearchError as exc:
        raise ExportError(str(exc)) from None
    if len(subj) > 1:
        raise ExportError("give at most one of msisdn, imsi, subscriber_ip")
    where, params = ["window_start < :hi", "window_end > :lo"], {"lo": lo, "hi": hi, "n": max_rows + 1}
    for key, col in (("detectors", "detector"), ("statuses", "status")):
        if p.get(key):
            where.append(f"{col} = ANY(:{key})")
            params[key] = list(p[key])
    if p.get("min_score") is not None:
        where.append("score >= :ms")
        params["ms"] = float(p["min_score"])
    if subj:
        where.append("subject_type = :st AND subject_value = :sv")
        params.update(st=subj[0][0], sv=subj[0][1])
    rows = conn.execute(text(f"SELECT * FROM anomaly WHERE {' AND '.join(where)} ORDER BY score DESC, id DESC LIMIT :n"),
                        params).all()
    if len(rows) > max_rows:
        raise ExportError(f"the query returns more than {max_rows} rows; narrow it")
    out = [{"window_start": _iso(r.window_start), "window_end": _iso(r.window_end), "detector": r.detector,
            "model_version": r.model_version, "score": r.score, "status": r.status, "subject_type": r.subject_type,
            r.subject_type: r.subject_value, "feature": r.feature, "observed": r.observed,
            "baseline_median": r.baseline_median, "baseline_mad": r.baseline_mad, "robust_z": r.robust_z,
            "explanation": r.explanation, "run_id": r.run_id, "id": r.id} for r in rows]
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "detectors": sorted(p.get("detectors") or []) or None,
         "statuses": sorted(p.get("statuses") or []) or None,
         "min_score": None if p.get("min_score") is None else str(p["min_score"]), "subject": list(subj[0]) if subj else None}
    return ExportData("anomalies", ANOMALY_COLUMNS, ANOMALY_PDF, out, q, set(),
                      {"anomaly_models": sorted({r.model_version for r in rows}), "anomaly_runs": sorted({r.run_id for r in rows if r.run_id})})


SOURCES = {"flows": flows, "aaa_sessions": aaa_sessions, "cdrs": cdrs, "nat_resolution": nat_resolution,
           "subscriber_timeline": subscriber_timeline, "ti_matches": ti_matches, "anomalies": anomalies}


REPORT_SOURCE = "case_report"


def run_source(conn: Connection, source_type: str, params: dict, *, max_rows: int, max_days: int) -> ExportData:
    if source_type == REPORT_SOURCE:                # E18: formal case report (sections, PDF / XLSX)
        from app.ipdr.exports import report as R
        if not isinstance(params, dict):
            raise ExportError("params must be an object")
        try:
            rep = R.build(conn, dict(params), max_days=max_days)
        except (R.ReportError, SearchError) as exc:
            raise ExportError(str(exc)) from None
        data = ExportData(REPORT_SOURCE, [s["id"] for s in rep["sections"]], [], [], rep["query"], rep["batches"],
                          rep["datasets"], report=rep)
        data.batches = {str(uuid.UUID(str(b))) for b in data.batches if b}
        return data
    if source_type not in SOURCES:
        raise ExportError(f"unknown source {source_type!r}; allowed {sorted(SOURCES)}")
    if not isinstance(params, dict):
        raise ExportError("params must be an object")
    try:
        data = SOURCES[source_type](conn, dict(params), max_rows, max_days)
    except SearchError as exc:
        raise ExportError(str(exc)) from None
    except TypeError as exc:                       # wrong parameter types for the analytics dataclasses
        raise ExportError(f"invalid parameters: {exc}") from None
    data.batches = {str(uuid.UUID(str(b))) for b in data.batches if b}
    return data
