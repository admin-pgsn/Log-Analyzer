"""IPDR overview dashboard (SEC-D2): read-only aggregates for one time window. No new data model.

Everything here is a count or a sum; no row carries a subscriber identifier, so masking does not change the answer
(the API still applies the case, permission and audit rules of every data endpoint). Days and hours are **IST**
(``Asia/Kolkata``), the zone of the Indian operators; the window itself is given in UTC.

* ``sources``: intake batches per operator and data kind (records parsed) — what arrived and in which format;
* ``flows_by_source``: flows in the window per operator and source type (file formats and collector protocols);
* ``ti_by_category``: threat-intel matches of flows in the window, per category;
* ``anomalies_by_type``: stored detections whose window starts in the range, per detector;
* ``top_destinations``: the 10 destinations (domain, else IP) with the most flows;
* ``top_countries``: destination countries (GeoIP at query time, active city dataset), when one exists;
* ``by_circle``: flows per subscriber-side telecom circle (cell-ID prefix; ``unknown`` without a cell);
* ``heatmap``: flows per IST date × IST hour (0-23);
* ``trend``: flows and bytes per IST date.

Performance (demo readiness): the flows of the window are read **twice**, once grouped by operator, source type,
IST day, IST hour and circle (from which the source, circle, heat-map and trend figures are summed) and once grouped
by destination (top destinations; countries need one GeoIP lookup per distinct destination). The answer is the same
as one query per figure; on 430,000 demo flows it takes about 1-2 s instead of 6 s.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics.geodata import versions as geo_versions
from app.ipdr.analytics.search import _iso, _time_range

IST = "Asia/Kolkata"


def overview(conn: Connection, time_from: datetime, time_to: datetime, *, max_days: int = 31) -> dict:
    lo, hi = _time_range(time_from, time_to, max_days)
    p = {"lo": lo, "hi": hi}
    win = "f.session_start >= :lo AND f.session_start < :hi"

    def rows(sql: str, params: dict | None = None) -> list[dict]:
        return [dict(r._mapping) for r in conn.execute(text(sql), params or p)]

    out: dict = {"window": {"time_from": _iso(lo), "time_to": _iso(hi)}, "timezone": "IST (Asia/Kolkata, UTC+05:30)"}
    out["sources"] = rows("""SELECT o.code AS operator, b.data_kind AS kind, count(*) AS batches,
                                    coalesce(sum(b.records_parsed), 0) AS records
                               FROM ingest_batches b JOIN operators o ON o.id = b.operator_id
                              WHERE b.status = 'completed' GROUP BY 1, 2 ORDER BY 1, 2""")
    # scan 1: operator × source type × IST day × IST hour × circle
    cube = rows(f"""SELECT o.code AS operator, f.source_type,
                           to_char(f.session_start AT TIME ZONE '{IST}', 'YYYY-MM-DD') AS day,
                           extract(hour FROM f.session_start AT TIME ZONE '{IST}')::int AS hour,
                           CASE WHEN f.cell_id ~ '^[A-Z]{{2}}-' THEN left(f.cell_id, 2) ELSE 'unknown' END AS circle,
                           count(*) AS flows, coalesce(sum(f.bytes_up), 0) AS up, coalesce(sum(f.bytes_down), 0) AS down
                      FROM ipdr_flow f JOIN operators o ON o.id = f.operator_id
                     WHERE {win} GROUP BY 1, 2, 3, 4, 5""")
    src, circ, heat, trend = defaultdict(lambda: [0, 0]), defaultdict(lambda: [0, 0]), defaultdict(int), defaultdict(lambda: [0, 0, 0])
    for r in cube:
        n, up, down = int(r["flows"]), int(r["up"]), int(r["down"])
        s = src[(r["operator"], r["source_type"])]
        s[0] += n
        s[1] += up + down
        c = circ[r["circle"]]
        c[0] += n
        c[1] += up + down
        heat[(r["day"], r["hour"])] += n
        t = trend[r["day"]]
        t[0] += n
        t[1] += up
        t[2] += down
    out["flows_by_source"] = [{"operator": k[0], "source_type": k[1], "flows": v[0], "bytes": v[1]}
                              for k, v in sorted(src.items(), key=lambda kv: (-kv[1][0], kv[0]))]
    out["by_circle"] = [{"circle": k, "flows": v[0], "bytes": v[1]} for k, v in sorted(circ.items(), key=lambda kv: (-kv[1][0], kv[0]))]
    out["heatmap"] = [{"day": d, "hour": h, "flows": n} for (d, h), n in sorted(heat.items())]
    out["trend"] = [{"day": d, "flows": v[0], "bytes_up": v[1], "bytes_down": v[2]} for d, v in sorted(trend.items())]
    out["total_flows"] = sum(v[0] for v in src.values())

    out["ti_by_category"] = rows("""SELECT m.category, count(DISTINCT (m.event_id, m.session_start)) AS flows,
                                           count(DISTINCT m.indicator_id) AS indicators
                                      FROM ti_match m WHERE m.session_start >= :lo AND m.session_start < :hi
                                     GROUP BY 1 ORDER BY 2 DESC, 1""")
    out["anomalies_by_type"] = rows("""SELECT detector, count(*) AS detections, round(max(score)::numeric, 1) AS max_score
                                         FROM anomaly WHERE window_start >= :lo AND window_start < :hi
                                        GROUP BY 1 ORDER BY 2 DESC, 1""")
    for r in out["anomalies_by_type"]:
        r["max_score"] = float(r["max_score"]) if r["max_score"] is not None else None

    # scan 2: destinations (top list + countries via one GeoIP lookup per distinct destination address)
    dest = rows(f"""SELECT host(f.dst_ip) AS ip, f.dst_domain AS domain, count(*) AS flows,
                           coalesce(sum(f.bytes_up + f.bytes_down), 0) AS bytes
                      FROM ipdr_flow f WHERE {win} GROUP BY 1, 2""")
    top = defaultdict(lambda: [0, 0])
    per_ip = defaultdict(int)
    for r in dest:
        t = top[r["domain"] or r["ip"]]
        t[0] += int(r["flows"])
        t[1] += int(r["bytes"])
        per_ip[r["ip"]] += int(r["flows"])
    out["top_destinations"] = [{"destination": k, "flows": v[0], "bytes": v[1]}
                               for k, v in sorted(top.items(), key=lambda kv: (-kv[1][0], kv[0]))[:10]]
    city = geo_versions(conn)["city"]
    if city is None or not per_ip:
        out["top_countries"] = []
        out["located_flows"] = None if city is None else 0
    else:
        located = rows("""SELECT d.ip, gc.country_code FROM unnest(CAST(:ips AS text[])) AS d(ip)
                            LEFT JOIN LATERAL (SELECT g.country_code FROM geoip_range g
                                                WHERE g.version_id = :v AND g.network >>= CAST(d.ip AS inet) LIMIT 1) gc ON true""",
                       {"ips": list(per_ip), "v": city["id"]})
        countries = defaultdict(int)
        for r in located:
            if r["country_code"]:
                countries[r["country_code"]] += per_ip[r["ip"]]
        out["top_countries"] = [{"country": k, "flows": n} for k, n in sorted(countries.items(), key=lambda kv: (-kv[1], kv[0]))][:15]
        out["located_flows"] = sum(countries.values())
    return out
