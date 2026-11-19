"""Advanced search over flows, AAA sessions and CDRs (IPDR-10; ARCHITECTURE §6.6).

Part of the ``AnalyticsStore`` swap point (§14.4): Stage 1 runs PostgreSQL SQL, Stage 3 runs the same
contract on ClickHouse. These functions only read; authorisation, masking and auditing are applied
by the API layer (``app.api.search_routes``).

Rules shared by every search:

* A time range is **required** and limited to ``max_days``. Flows match on ``session_start`` in
  ``[time_from, time_to)``, so PostgreSQL prunes the day partitions outside the range. With
  ``include_overlapping`` (SEC-D2) a flow that started up to ``OVERLAP_LOOKBACK`` (24 h) before the window but was
  still running inside it (``session_end >= time_from``) matches too; longer flows are not found that way (README L-58).
  AAA sessions match when they were active at any point in the range; CDRs match on ``start_time``.
* Results come in a deterministic order (time, then id) with **keyset pagination**: the cursor holds
  the last row's key and a hash of the query, so a cursor cannot be reused with other filters.
* All filter values are normalised the way ingestion normalises them (MSISDN as E.164 digits without ``+``, so
  ``+91 98765 43210``, ``09876543210`` and ``9876543210`` find the same subscriber; canonical IP/CIDR,
  lower-case domain), so a search finds what ingestion stored.
* **India rules (SEC-D1).** Every row states its identity ``flags`` (``app.ingest.identity``: non-Indian or M2M
  number, inbound roamer, IMEI Luhn failure); ``flag`` restricts a search to rows with that flag. ``circle``
  restricts flows and CDRs to the subscriber-side telecom circle (cell-ID prefix, ``app.analytics.regions``).

**Identity attribution of flows.** Many flow records carry no subscriber identity (collector flows
never do; some operator IPDR rows do not). An MSISDN/IMSI/IMEI search therefore returns flows whose
own record carries the identifier, **plus** flows with no identity that fall inside an AAA session of
that subscriber on the same operator and subscriber IP. Each row states its ``basis``
(``flow_record`` or ``aaa_session``, with the session cited) so the analyst can see how the row was
attributed. An AAA session without a Stop ends at the next session start on that address (the same
rule as the NAT resolver), so a reused address is not attributed to the earlier subscriber.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import ipaddress
import json
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

from app.ipdr.analytics.geodata import CAVEAT, GEO_COLUMNS, exists_clause, geo_of, lateral_sql
from app.ipdr.analytics.geodata import versions as geo_versions
from app.ipdr.analytics import regions
from app.ipdr.ingest import identity as india
from app.ipdr.ingest import normalize as norm

UTC = timezone.utc
DOMAIN_RE = re.compile(r"^(\*\.)?[a-z0-9_-]+(\.[a-z0-9_-]+)*$")
SOURCE_TYPES = ("ipfix", "nfv9", "nfv5", "sflow", "prop")
RECORD_TYPES = ("voice", "sms", "data")
IDENTITY_KEYS = ("msisdn", "imsi", "imei")
OVERLAP_LOOKBACK = timedelta(hours=24)      # SEC-D2: how far back a flow overlapping the window may have started


class SearchError(ValueError):
    """Invalid search request (reported to the client as 422)."""


@dataclass
class Page:
    kind: str
    query: dict                 # normalised filters, JSON-safe (str/int/list/None)
    query_sha256: str
    rows: list[dict]
    next_cursor: str | None
    total: int | None = None
    notes: list[str] = field(default_factory=list)


# ============================================================================ normalisation helpers
def _ts(value: datetime | None, name: str) -> datetime:
    if value is None:
        raise SearchError(f"{name} is required")
    if value.tzinfo is None:
        raise SearchError(f"{name} must include a UTC offset")
    return value.astimezone(UTC)


def _time_range(t_from, t_to, max_days: int) -> tuple[datetime, datetime]:
    lo, hi = _ts(t_from, "time_from"), _ts(t_to, "time_to")
    if hi <= lo:
        raise SearchError("time_to must be after time_from")
    if hi - lo > timedelta(days=max_days):
        raise SearchError(f"time range is limited to {max_days} days; narrow the range or page through it")
    return lo, hi


def _ip_or_net(value: str | None, name: str) -> tuple[str, bool] | None:
    """Canonical (text, is_network). A bare address or a full-length prefix is a single host."""
    if value is None or not str(value).strip():
        return None
    v = str(value).strip()
    try:
        if "/" in v:
            net = ipaddress.ip_network(v, strict=False)
            if net.prefixlen == net.max_prefixlen:
                return str(net.network_address), False
            return str(net), True
        return str(ipaddress.ip_address(v)), False
    except ValueError:
        raise SearchError(f"{name}: not an IP address or CIDR: {v!r}") from None


def _port(value: int | None, name: str) -> int | None:
    if value is None:
        return None
    if not isinstance(value, int) or not 0 <= value <= 65535:
        raise SearchError(f"{name} must be 0-65535")
    return value


def _domain(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    v = value.strip().lower().rstrip(".")
    if len(v) > 253 or not DOMAIN_RE.fullmatch(v):
        raise SearchError("domain must be a host name, optionally starting with '*.' (e.g. *.example.net)")
    if v.startswith("*.") and "." not in v[2:] and len(v[2:]) < 2:
        raise SearchError("wildcard domain suffix is too short")
    return v


def _identity(key: str, value: str | None) -> str | None:
    if value is None or not str(value).strip():
        return None
    try:
        return {"msisdn": norm.msisdn_e164, "imsi": norm.imsi, "imei": norm.imei}[key](str(value).strip())
    except norm.NormalizationError as exc:
        raise SearchError(f"{key}: {exc.detail}") from None


def _flag(value: str | None) -> str | None:
    v = (value or "").strip().lower() or None
    if v is not None and v not in india.FLAGS:
        raise SearchError(f"flag must be one of {list(india.FLAGS)}")
    return v


# Demo readiness (performance, same results): one flag's condition from the CASE branches of the SQL function
# ipdr_identity_flags (migration 0017), so a flag search evaluates only that branch instead of all four (with the
# IMEI Luhn check) on every flow. tests/test_india_rules.py keeps both equal on the same values.
FLAG_SQL = {
    "non_indian_msisdn": "(<m> IS NOT NULL AND <m> !~ '^91[6-9][0-9]{9}$' AND <m> !~ '^91[0-9]{13}$')",
    "m2m_msisdn": "(<m> ~ '^91[0-9]{13}$')",
    "inbound_roamer": "(<i> IS NOT NULL AND left(<i>, 3) NOT IN ('404', '405'))",
    "imei_luhn_fail": "(<e> IS NOT NULL AND length(<e>) = 15 AND NOT <luhn15>)",
}
# ipdr_luhn_ok(e) for a 15-character e, without its per-row generate_series: digits 2, 4, … 14 (from the left) are
# doubled; a non-digit value is not Luhn-valid, as in the function. Equality: tests/test_india_rules.py.
_LUHN15 = ("CASE WHEN <e> ~ '^[0-9]{15}$' THEN (" + " + ".join(
    f"((substr(<e>, {k}, 1)::int * 2) % 10 + (substr(<e>, {k}, 1)::int * 2) / 10)" if k % 2 == 0
    else f"substr(<e>, {k}, 1)::int" for k in range(1, 16)) + ") % 10 = 0 ELSE false END")


def flag_sql(flag: str, msisdn: str, imsi: str, imei: str) -> str:
    """SQL condition "this row has ``flag``" over the given column expressions (``flag`` already validated)."""
    return FLAG_SQL[flag].replace("<luhn15>", _LUHN15).replace("<m>", msisdn).replace("<i>", imsi).replace("<e>", imei)


def _circle(value: str | None) -> str | None:
    try:
        return regions.circle_code(value)
    except ValueError as exc:
        raise SearchError(str(exc)) from None


def _protocol(value) -> int | None:
    if value is None or str(value).strip() == "":
        return None
    try:
        return norm.protocol(str(value))
    except norm.NormalizationError:
        raise SearchError(f"protocol: unknown protocol {value!r} (number 0-255 or TCP/UDP/ICMP/...)") from None


def _limit(limit: int, max_limit: int) -> int:
    if not isinstance(limit, int) or not 1 <= limit <= max_limit:
        raise SearchError(f"limit must be 1-{max_limit}")
    return limit


def _order(order: str) -> str:
    if order not in ("asc", "desc"):
        raise SearchError("order must be 'asc' or 'desc'")
    return order


def _iso(v: datetime | None) -> str | None:
    return None if v is None else v.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _query_hash(kind: str, query: dict) -> str:
    return hashlib.sha256(json.dumps({"kind": kind, **query}, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _encode_cursor(qhash: str, t: datetime, row_id) -> str:
    raw = json.dumps({"q": qhash[:16], "t": _iso(t), "id": str(row_id)}, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str | None, qhash: str) -> tuple[datetime, str] | None:
    if not cursor:
        return None
    try:
        data = json.loads(base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)))
        t = datetime.fromisoformat(data["t"].replace("Z", "+00:00"))
        row_id = str(data["id"])
        q = data["q"]
    except (ValueError, KeyError, TypeError, binascii.Error, AttributeError):
        raise SearchError("cursor is not valid") from None
    if q != qhash[:16]:
        raise SearchError("cursor belongs to a different query; repeat the search without a cursor")
    return t, row_id


def _operator_id(conn: Connection, code: str | None) -> int | None:
    if not code:
        return None
    oid = conn.execute(text("SELECT id FROM operators WHERE code = :c"), {"c": code}).scalar()
    if oid is None:
        raise SearchError(f"unknown operator {code!r}")
    return oid


def _ip_clause(col: str, param: str, value: tuple[str, bool], params: dict) -> str:
    params[param] = value[0]
    return f"{col} {'<<=' if value[1] else '='} CAST(:{param} AS inet)"


def _like_escape(s: str) -> str:
    return s.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def set_timeout(conn: Connection, seconds: int) -> None:
    """Statement timeout for the rest of the current transaction."""
    conn.execute(text("SELECT set_config('statement_timeout', :v, true)"), {"v": f"{int(seconds * 1000)}"})


# ============================================================================ flows
FLOW_COLUMNS = """
  p.event_id, o.code AS operator, p.source_type, p.session_start, p.session_end, p.duration_ms,
  host(p.subscriber_ip) AS subscriber_ip, p.subscriber_port, host(p.nat_public_ip) AS nat_public_ip,
  p.nat_public_port, host(p.dst_ip) AS dst_ip, p.dst_port, p.dst_domain, p.domain_source, p.protocol,
  p.app_protocol, p.bytes_up, p.bytes_down, p.packets_up, p.packets_down, p.sampling_rate,
  p.msisdn, p.imsi, p.imei, p.imeisv, p.attribution, p.apn, p.rat_type, p.cell_id, p.session_type,
  p.ingest_batch_id, p.source_record_ref,
  coalesce(s1.id, s2.id) AS aaa_id, coalesce(s1.session_id, s2.session_id) AS aaa_session_id,
  coalesce(s1.msisdn, s2.msisdn) AS aaa_msisdn, coalesce(s1.imsi, s2.imsi) AS aaa_imsi,
  coalesce(s1.imei, s2.imei) AS aaa_imei, coalesce(s1.acct_start, s2.acct_start) AS aaa_acct_start,
  coalesce(s1.acct_stop, s2.acct_stop) AS aaa_acct_stop,
  coalesce(s1.source_record_ref, s2.source_record_ref) AS aaa_source_record_ref,
  coalesce(s1.ingest_batch_id, s2.ingest_batch_id) AS aaa_ingest_batch_id
"""

# A session with no Stop ends at the next session start on the same address (half-open).
AAA_COVERS = """
  a.operator_id = {f}.operator_id AND a.framed_ip = {f}.subscriber_ip AND a.acct_start <= {f}.session_start
  AND ((a.acct_stop IS NOT NULL AND {f}.session_start <= a.acct_stop)
       OR (a.acct_stop IS NULL AND NOT EXISTS (
            SELECT 1 FROM aaa_session a2 WHERE a2.operator_id = a.operator_id AND a2.framed_ip = a.framed_ip
               AND a2.acct_start > a.acct_start AND a2.acct_start <= {f}.session_start)))
"""


@dataclass
class FlowSearch:
    time_from: datetime
    time_to: datetime
    operator: str | None = None
    subscriber_ip: str | None = None
    public_ip: str | None = None
    public_port: int | None = None
    dst_ip: str | None = None
    dst_port: int | None = None
    domain: str | None = None
    msisdn: str | None = None
    imsi: str | None = None
    imei: str | None = None
    protocol: int | str | None = None
    source_types: list[str] | None = None
    dst_country: str | None = None       # SEC-10: destination geography / network (GeoIP at query time)
    dst_region: str | None = None
    dst_city: str | None = None
    dst_asn: int | None = None
    flag: str | None = None              # SEC-D1: India-rule identity flag
    circle: str | None = None            # SEC-D1: subscriber-side circle (cell-ID prefix)
    include_overlapping: bool = False    # SEC-D2: also flows that started before the window but overlap it
    order: str = "asc"


def _geo_filters(s: FlowSearch) -> dict:
    cc = (s.dst_country or "").strip().upper() or None
    if cc is not None and not re.fullmatch(r"[A-Z]{2}", cc):
        raise SearchError("dst_country must be an ISO 3166 alpha-2 code, e.g. IN")
    region = (s.dst_region or "").strip()[:100] or None
    city = (s.dst_city or "").strip()[:100] or None
    if s.dst_asn is not None and (not isinstance(s.dst_asn, int) or not 0 <= s.dst_asn <= 4294967295):
        raise SearchError("dst_asn must be 0-4294967295")
    return {"dst_country": cc, "dst_region": region, "dst_city": city, "dst_asn": s.dst_asn}


def _flow_query(s: FlowSearch, max_days: int) -> dict:
    lo, hi = _time_range(s.time_from, s.time_to, max_days)
    ident = {k: _identity(k, getattr(s, k)) for k in IDENTITY_KEYS}
    given = [k for k, v in ident.items() if v]
    if len(given) > 1:
        raise SearchError("give at most one of msisdn, imsi, imei per search")
    st = sorted(set(s.source_types or []))
    bad = [x for x in st if x not in SOURCE_TYPES]
    if bad:
        raise SearchError(f"source_types: unknown {bad}; allowed {list(SOURCE_TYPES)}")
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "operator": s.operator or None,
         "subscriber_ip": None, "public_ip": None, "public_port": _port(s.public_port, "public_port"),
         "dst_ip": None, "dst_port": _port(s.dst_port, "dst_port"), "domain": _domain(s.domain),
         **ident, "protocol": _protocol(s.protocol), "source_types": st or None, **_geo_filters(s),
         "flag": _flag(s.flag), "circle": _circle(s.circle), "include_overlapping": bool(s.include_overlapping),
         "order": _order(s.order)}
    for key in ("subscriber_ip", "public_ip", "dst_ip"):
        v = _ip_or_net(getattr(s, key), key)
        q[key] = v[0] if v else None
    return q


@dataclass
class _FlowPlan:
    q: dict
    params: dict
    where: list[str]
    ident_key: str | None
    geo: dict

    def branches(self, conds: list[str], with_limit: bool, direction: str = "ASC") -> str:
        """Matching flows as ``f.* + aaa_id`` (UNION of native and AAA-attributed rows when an identity is given)."""
        cond = " AND ".join(conds)
        lim = " LIMIT :n" if with_limit else ""
        order = f" ORDER BY f.session_start {direction}, f.event_id {direction}" if with_limit else ""
        if self.ident_key is None:
            return f"(SELECT f.*, NULL::uuid AS aaa_id FROM ipdr_flow f WHERE {cond}{order}{lim})"
        k = self.ident_key
        native = f"(SELECT f.*, NULL::uuid AS aaa_id FROM ipdr_flow f WHERE {cond} AND f.{k} = :ident{order}{lim})"
        via_aaa = f"""(SELECT DISTINCT ON (f.session_start, f.event_id) f.*, s.id AS aaa_id
              FROM (SELECT a.id, a.operator_id, a.framed_ip, a.acct_start, a.acct_stop,
                           (SELECT min(a2.acct_start) FROM aaa_session a2 WHERE a2.operator_id = a.operator_id
                               AND a2.framed_ip = a.framed_ip AND a2.acct_start > a.acct_start) AS next_start
                      FROM aaa_session a WHERE a.{k} = :ident AND a.acct_start < :t_to) s
              JOIN ipdr_flow f ON f.operator_id = s.operator_id AND f.subscriber_ip = s.framed_ip
                   AND f.session_start >= s.acct_start
                   AND ((s.acct_stop IS NOT NULL AND f.session_start <= s.acct_stop)
                        OR (s.acct_stop IS NULL AND (s.next_start IS NULL OR f.session_start < s.next_start)))
             WHERE f.attribution = 'none' AND {cond}
             ORDER BY f.session_start {direction}, f.event_id {direction}, s.acct_start DESC{lim})"""
        return f"{native} UNION ALL {via_aaa}"


def _plan_flows(conn: Connection, s: FlowSearch, max_days: int, geo: dict | None = None) -> _FlowPlan:
    q = _flow_query(s, max_days)
    geo = geo if geo is not None else geo_versions(conn)
    q["geo_city_version_id"] = geo["city"]["id"] if geo["city"] else None
    q["geo_asn_version_id"] = geo["asn"]["id"] if geo["asn"] else None
    params: dict = {"t_from": datetime.fromisoformat(q["time_from"].replace("Z", "+00:00")),
                    "t_to": datetime.fromisoformat(q["time_to"].replace("Z", "+00:00")),
                    "gcv": q["geo_city_version_id"], "gav": q["geo_asn_version_id"]}
    if q["include_overlapping"]:
        # Started at most OVERLAP_LOOKBACK before the window (keeps partition pruning) and still running in it.
        params["t_back"] = params["t_from"] - OVERLAP_LOOKBACK
        where = ["f.session_start >= :t_back", "f.session_start < :t_to",
                 "(f.session_start >= :t_from OR coalesce(f.session_end, f.session_start) >= :t_from)"]
    else:
        where = ["f.session_start >= :t_from", "f.session_start < :t_to"]
    oid = _operator_id(conn, q["operator"])
    if oid is not None:
        params["op"] = oid
        where.append("f.operator_id = :op")
    for key, col in (("subscriber_ip", "f.subscriber_ip"), ("public_ip", "f.nat_public_ip"), ("dst_ip", "f.dst_ip")):
        if q[key]:
            where.append(_ip_clause(col, key, _ip_or_net(q[key], key), params))
    for key, col in (("public_port", "f.nat_public_port"), ("dst_port", "f.dst_port"), ("protocol", "f.protocol")):
        if q[key] is not None:
            params[key] = q[key]
            where.append(f"{col} = :{key}")
    if q["domain"]:
        if q["domain"].startswith("*."):
            apex = q["domain"][2:]
            params.update(apex=apex, like="%." + _like_escape(apex))
            where.append("(f.dst_domain = :apex OR f.dst_domain LIKE :like ESCAPE '\\')")
        else:
            params["domain"] = q["domain"]
            where.append("f.dst_domain = :domain")
    if q["source_types"]:
        params["st"] = q["source_types"]
        where.append("f.source_type = ANY(:st)")
    if q["circle"]:
        params["circle_like"] = q["circle"] + "-%"
        where.append("f.cell_id LIKE :circle_like")
    if q["flag"]:
        # The flow's own identifiers, or (for flows without them) the covering AAA session's (SEC-D1).
        # Performance, same results (demo readiness; final round): the flows without identifiers that a flagged AAA
        # session covers (AAA_COVERS semantics: same operator and IP, from the session start to its Stop, or to the next
        # session on that IP while it has no Stop) are found once, from the few flagged sessions through the
        # (operator_id, subscriber_ip, session_start) index, and passed as (event_id, session_start) keys. Before, a
        # correlated EXISTS ran for every candidate flow, twice per search (page and total); the M2M search on the
        # demo data took 4.0-4.1 s. tests/test_search.py compares every flag with the original formulation.
        fl = q["flag"]
        keys = conn.execute(text(
            "SELECT DISTINCT f.event_id, f.session_start FROM ("
            " SELECT a.operator_id, a.framed_ip, a.acct_start, a.acct_stop,"
            "        (SELECT min(a2.acct_start) FROM aaa_session a2 WHERE a2.operator_id = a.operator_id"
            "            AND a2.framed_ip = a.framed_ip AND a2.acct_start > a.acct_start) AS next_start"
            " FROM aaa_session a WHERE a.framed_ip IS NOT NULL AND a.acct_start < :t_to AND "
            + flag_sql(fl, "a.msisdn", "a.imsi", "a.imei") + ") s "
            "JOIN ipdr_flow f ON f.operator_id = s.operator_id AND f.subscriber_ip = s.framed_ip"
            " AND f.session_start >= s.acct_start"
            " AND ((s.acct_stop IS NOT NULL AND f.session_start <= s.acct_stop)"
            "      OR (s.acct_stop IS NULL AND (s.next_start IS NULL OR f.session_start < s.next_start)))"
            " WHERE f.attribution = 'none' AND f.session_start >= :lo AND f.session_start < :t_to"),
            {"t_to": params["t_to"], "lo": params.get("t_back", params["t_from"])}).all()
        own = flag_sql(fl, "f.msisdn", "f.imsi", "f.imei")
        if keys:
            params["flag_eids"] = [str(k[0]) for k in keys]
            params["flag_starts"] = [k[1] for k in keys]
            where.append("(" + own + " OR (f.event_id, f.session_start) IN (SELECT * FROM unnest("
                         "CAST(:flag_eids AS uuid[]), CAST(:flag_starts AS timestamptz[]))))")
        else:
            where.append(own)
    city_filters = [(k, c) for k, c in (("dst_country", "g.country_code = :dst_country"),
                                        ("dst_region", "lower(g.region) = lower(:dst_region)"),
                                        ("dst_city", "lower(g.city) = lower(:dst_city)")) if q[k]]
    if city_filters:
        if geo["city"] is None:
            raise SearchError("no active GeoIP city dataset: load one with python -m app.geo load")
        for k, _ in city_filters:
            params[k] = q[k]
        where.append(exists_clause("city", " AND ".join(c for _, c in city_filters)))
    if q["dst_asn"] is not None:
        if geo["asn"] is None:
            raise SearchError("no active GeoIP ASN dataset: load one with python -m app.geo load")
        params["dst_asn"] = q["dst_asn"]
        where.append(exists_clause("asn", "g.asn = :dst_asn"))
    ident_key = next((k for k in IDENTITY_KEYS if q[k]), None)
    if ident_key:
        params["ident"] = q[ident_key]
    return _FlowPlan(q, params, where, ident_key, geo)


def flow_set(conn: Connection, s: FlowSearch, max_days: int = 31, geo: dict | None = None) -> tuple[dict, str, dict]:
    """(normalised query, SQL of the matching flows as ``f.* + aaa_id``, params) for aggregations (SEC-10)."""
    plan = _plan_flows(conn, s, max_days, geo)
    return plan.q, plan.branches(plan.where, False), plan.params


def search_flows(conn: Connection, s: FlowSearch, *, limit: int = 100, cursor: str | None = None,
                 with_total: bool = False, max_days: int = 31, max_limit: int = 1000) -> Page:
    plan = _plan_flows(conn, s, max_days)
    q, params = plan.q, plan.params
    limit = _limit(limit, max_limit)
    qhash = _query_hash("flows", q)
    after = _decode_cursor(cursor, qhash)
    params["n"] = limit + 1
    desc = q["order"] == "desc"
    direction = "DESC" if desc else "ASC"
    key_order = f"session_start {direction}, event_id {direction}"
    page_where = list(plan.where)
    if after:
        params["c_t"], params["c_id"] = after[0], uuid.UUID(after[1])
        page_where.append(f"(f.session_start, f.event_id) {'<' if desc else '>'} (:c_t, :c_id)")

    sql = f"""
WITH page AS (
  SELECT * FROM ({plan.branches(page_where, True, direction)}) u ORDER BY {key_order} LIMIT :n
)
SELECT {FLOW_COLUMNS}, {GEO_COLUMNS}
  FROM page p JOIN operators o ON o.id = p.operator_id
  LEFT JOIN aaa_session s1 ON s1.id = p.aaa_id
  LEFT JOIN LATERAL (
    SELECT a.* FROM aaa_session a
     WHERE p.aaa_id IS NULL AND p.attribution = 'none' AND {AAA_COVERS.format(f='p')}
     ORDER BY a.acct_start DESC LIMIT 1
  ) s2 ON true
  {lateral_sql('p.dst_ip')}
 ORDER BY p.{key_order.replace(', ', ', p.')}
"""
    rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    total = None
    if with_total:
        total = conn.execute(text(f"SELECT count(*) FROM ({plan.branches(plan.where, False)}) u"), params).scalar_one()
    has_more = len(rows) > limit
    rows = rows[:limit]
    nxt = _encode_cursor(qhash, rows[-1]["session_start"], rows[-1]["event_id"]) if has_more else None
    notes = []
    if plan.ident_key:
        notes.append("identity search includes flows without identifiers that fall inside an AAA session of the "
                     "subscriber (basis = aaa_session)")
    if plan.geo["city"] or plan.geo["asn"]:
        notes.append("geo: " + ", ".join(f"{k} dataset {v['source']}/{v['version_label']} (id {v['id']})"
                                         for k, v in plan.geo.items() if v) + ". " + CAVEAT)
    return Page("flows", q, qhash, [_flow_row(r) for r in rows], nxt, total, notes)


def _flow_row(r: dict) -> dict:
    if r["aaa_id"] is not None:
        identity = {"basis": "aaa_session", "msisdn": r["aaa_msisdn"], "imsi": r["aaa_imsi"], "imei": r["aaa_imei"],
                    "imeisv": None, "aaa_session": {
                        "id": str(r["aaa_id"]), "session_id": r["aaa_session_id"], "acct_start": _iso(r["aaa_acct_start"]),
                        "acct_stop": _iso(r["aaa_acct_stop"]), "ingest_batch_id": str(r["aaa_ingest_batch_id"]),
                        "source_record_ref": r["aaa_source_record_ref"]}}
    elif r["attribution"] != "none":
        identity = {"basis": "flow_record", "msisdn": r["msisdn"], "imsi": r["imsi"], "imei": r["imei"],
                    "imeisv": r["imeisv"], "aaa_session": None}
    else:
        identity = {"basis": "none", "msisdn": None, "imsi": None, "imei": None, "imeisv": None, "aaa_session": None}
    out = {k: r[k] for k in ("operator", "source_type", "duration_ms", "subscriber_ip", "subscriber_port",
                             "nat_public_ip", "nat_public_port", "dst_ip", "dst_port", "dst_domain", "domain_source",
                             "protocol", "app_protocol", "bytes_up", "bytes_down", "packets_up", "packets_down",
                             "sampling_rate", "apn", "rat_type", "cell_id", "session_type", "source_record_ref")}
    identity["flags"] = india.identity_flags(identity["msisdn"], identity["imsi"], identity["imei"])
    out.update(event_id=str(r["event_id"]), session_start=_iso(r["session_start"]), session_end=_iso(r["session_end"]),
               ingest_batch_id=str(r["ingest_batch_id"]), identity=identity,
               geo=geo_of(r) if "geo_country" in r else None)
    return out


# ============================================================================ AAA sessions
@dataclass
class AaaSearch:
    time_from: datetime
    time_to: datetime
    operator: str | None = None
    framed_ip: str | None = None
    msisdn: str | None = None
    imsi: str | None = None
    imei: str | None = None
    flag: str | None = None              # SEC-D1
    order: str = "asc"


def search_aaa(conn: Connection, s: AaaSearch, *, limit: int = 100, cursor: str | None = None,
               with_total: bool = False, max_days: int = 31, max_limit: int = 1000) -> Page:
    lo, hi = _time_range(s.time_from, s.time_to, max_days)
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "operator": s.operator or None,
         "framed_ip": None, **{k: _identity(k, getattr(s, k)) for k in IDENTITY_KEYS}, "flag": _flag(s.flag),
         "order": _order(s.order)}
    fip = _ip_or_net(s.framed_ip, "framed_ip")
    q["framed_ip"] = fip[0] if fip else None
    limit = _limit(limit, max_limit)
    qhash = _query_hash("aaa", q)
    after = _decode_cursor(cursor, qhash)
    params: dict = {"t_from": lo, "t_to": hi, "n": limit + 1}
    # Active at any point in [t_from, t_to): started before the end, ended (or inferred end) after the start.
    where = ["a.acct_start < :t_to",
             "(a.acct_stop >= :t_from OR (a.acct_stop IS NULL AND (nx.next_start IS NULL OR nx.next_start > :t_from)))"]
    oid = _operator_id(conn, q["operator"])
    if oid is not None:
        params["op"] = oid
        where.append("a.operator_id = :op")
    if fip:
        where.append(_ip_clause("a.framed_ip", "fip", fip, params))
    for k in IDENTITY_KEYS:
        if q[k]:
            params[k] = q[k]
            where.append(f"a.{k} = :{k}")
    if q["flag"]:
        where.append(flag_sql(q["flag"], "a.msisdn", "a.imsi", "a.imei"))
    desc = q["order"] == "desc"
    d = "DESC" if desc else "ASC"
    page_where = list(where)
    if after:
        params["c_t"], params["c_id"] = after[0], uuid.UUID(after[1])
        page_where.append(f"(a.acct_start, a.id) {'<' if desc else '>'} (:c_t, :c_id)")
    base = """FROM aaa_session a JOIN operators o ON o.id = a.operator_id
      LEFT JOIN LATERAL (SELECT min(a2.acct_start) AS next_start FROM aaa_session a2
                          WHERE a.acct_stop IS NULL AND a2.operator_id = a.operator_id
                            AND a2.framed_ip = a.framed_ip AND a2.acct_start > a.acct_start) nx ON true"""
    sql = f"""SELECT a.id, o.code AS operator, a.realm, host(a.framed_ip) AS framed_ip, a.msisdn, a.imsi, a.imei,
                     a.imeisv, a.session_id, host(a.nas_ip) AS nas_ip, a.acct_start, a.acct_stop, a.last_interim,
                     coalesce(a.acct_stop, nx.next_start) AS effective_end, a.rat_type, a.cell_id,
                     a.ingest_batch_id, a.source_record_ref
              {base} WHERE {' AND '.join(page_where)} ORDER BY a.acct_start {d}, a.id {d} LIMIT :n"""
    rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    total = conn.execute(text(f"SELECT count(*) {base} WHERE {' AND '.join(where)}"), params).scalar_one() \
        if with_total else None
    has_more = len(rows) > limit
    rows = rows[:limit]
    nxt = _encode_cursor(qhash, rows[-1]["acct_start"], rows[-1]["id"]) if has_more else None
    out = []
    for r in rows:
        r.update(id=str(r["id"]), ingest_batch_id=str(r["ingest_batch_id"]), acct_start=_iso(r["acct_start"]),
                 acct_stop=_iso(r["acct_stop"]), last_interim=_iso(r["last_interim"]),
                 effective_end=_iso(r["effective_end"]), stop_inferred=r["acct_stop"] is None,
                 flags=india.identity_flags(r["msisdn"], r["imsi"], r["imei"]))
        out.append(r)
    return Page("aaa", q, qhash, out, nxt, total,
                ["a session without a Stop record ends at the next session start on the same address "
                 "(effective_end; stop_inferred = true)"])


# ============================================================================ CDRs
@dataclass
class CdrSearch:
    time_from: datetime
    time_to: datetime
    operator: str | None = None
    msisdn: str | None = None          # either party (A or B number)
    imsi: str | None = None
    imei: str | None = None
    record_type: str | None = None
    flag: str | None = None              # SEC-D1
    circle: str | None = None            # SEC-D1: cell-ID prefix of the served subscriber's cell
    order: str = "asc"


def search_cdr(conn: Connection, s: CdrSearch, *, limit: int = 100, cursor: str | None = None,
               with_total: bool = False, max_days: int = 31, max_limit: int = 1000) -> Page:
    lo, hi = _time_range(s.time_from, s.time_to, max_days)
    if s.record_type is not None and s.record_type not in RECORD_TYPES:
        raise SearchError(f"record_type must be one of {list(RECORD_TYPES)}")
    q = {"time_from": _iso(lo), "time_to": _iso(hi), "operator": s.operator or None,
         **{k: _identity(k, getattr(s, k)) for k in IDENTITY_KEYS}, "record_type": s.record_type,
         "flag": _flag(s.flag), "circle": _circle(s.circle), "order": _order(s.order)}
    limit = _limit(limit, max_limit)
    qhash = _query_hash("cdr", q)
    after = _decode_cursor(cursor, qhash)
    params: dict = {"t_from": lo, "t_to": hi, "n": limit + 1}
    where = ["c.start_time >= :t_from", "c.start_time < :t_to"]
    oid = _operator_id(conn, q["operator"])
    if oid is not None:
        params["op"] = oid
        where.append("c.operator_id = :op")
    if q["msisdn"]:
        params["msisdn"] = q["msisdn"]
        where.append("(c.a_msisdn = :msisdn OR c.b_number = :msisdn)")
    for k in ("imsi", "imei", "record_type"):
        if q[k]:
            params[k] = q[k]
            where.append(f"c.{k} = :{k}")
    if q["flag"]:
        where.append(flag_sql(q["flag"], "c.a_msisdn", "c.imsi", "c.imei"))
    if q["circle"]:
        params["circle_like"] = q["circle"] + "-%"
        where.append("c.cell_id LIKE :circle_like")
    desc = q["order"] == "desc"
    d = "DESC" if desc else "ASC"
    page_where = list(where)
    if after:
        params["c_t"], params["c_id"] = after[0], uuid.UUID(after[1])
        page_where.append(f"(c.start_time, c.id) {'<' if desc else '>'} (:c_t, :c_id)")
    base = "FROM cdr_record c JOIN operators o ON o.id = c.operator_id"
    sql = f"""SELECT c.id, o.code AS operator, c.record_type, c.direction, c.a_msisdn, c.b_number, c.imsi, c.imei,
                     c.start_time, c.duration_s, c.cell_id, c.lac, c.ingest_batch_id, c.source_record_ref
              {base} WHERE {' AND '.join(page_where)} ORDER BY c.start_time {d}, c.id {d} LIMIT :n"""
    rows = [dict(r._mapping) for r in conn.execute(text(sql), params)]
    total = conn.execute(text(f"SELECT count(*) {base} WHERE {' AND '.join(where)}"), params).scalar_one() \
        if with_total else None
    has_more = len(rows) > limit
    rows = rows[:limit]
    nxt = _encode_cursor(qhash, rows[-1]["start_time"], rows[-1]["id"]) if has_more else None
    for r in rows:
        r.update(id=str(r["id"]), ingest_batch_id=str(r["ingest_batch_id"]), start_time=_iso(r["start_time"]),
                 flags=india.identity_flags(r["a_msisdn"], r["imsi"], r["imei"]))
    return Page("cdr", q, qhash, rows, nxt, total)
