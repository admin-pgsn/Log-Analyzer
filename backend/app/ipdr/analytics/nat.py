"""NAT/PAT resolution and AAA attribution (IPDR-03; ARCHITECTURE §6.1).

Part of the ``AnalyticsStore`` swap point (§14.4): Stage 1 runs PostgreSQL SQL; Stage 3 runs the same
contract on ClickHouse. The function only reads; authorisation, masking and auditing are applied by
the API layer.

Algorithm for a query (public IP, optional port, time ``ts``, tolerance ``tol``):

1. NAT candidates: allocations of that public IP whose port block contains the port (any block if
   no port), whose protocol matches when both are known, and whose allocation interval (inclusive;
   open-ended if no release was seen) overlaps ``[ts − tol, ts + tol]``.
2. For each candidate, AAA sessions of the same operator on the private IP overlapping the same
   window. A session with no Stop record ends at the next session start on that IP (otherwise the
   later reuse of the address would look like a second subscriber); if there is none it stays open.
3. **Never silently pick one**: every (allocation, session) pair is returned, ranked by a confidence
   score with the factors that lowered it. Status: ``none`` (no candidate), ``unique`` (one distinct
   subscriber), ``ambiguous`` (several).
"""
from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.engine import Connection

MAX_TOLERANCE_S = 300

FACTORS = {
    "no_port": (40, "no source port given: a shared CGNAT address serves many subscribers at once"),
    "port_in_block": (5, "port matched a port block (PBA), not a per-session translation"),
    "nat_edge_of_tolerance": (25, "the time falls outside the allocation and matches only within the tolerance"),
    "allocation_open_ended": (10, "no release was logged for this allocation"),
    "aaa_edge_of_tolerance": (15, "the time falls outside the AAA session and matches only within the tolerance"),
    "aaa_stop_missing": (10, "the AAA session has no Stop record; its end is inferred"),
    "no_aaa_session": (50, "no AAA session found for the private address: subscriber unknown"),
}

SQL = text("""
WITH nat AS (
  SELECT n.id, n.operator_id, o.code AS operator, n.nat_device, n.realm, host(n.private_ip) AS private_ip,
         host(n.public_ip) AS public_ip, n.port_start, n.port_end, n.protocol, n.alloc_start, n.alloc_end,
         n.event_kind, n.ingest_batch_id, n.source_record_ref
    FROM nat_translation n JOIN operators o ON o.id = n.operator_id
   WHERE n.public_ip = CAST(:ip AS inet)
     AND (CAST(:port AS int) IS NULL OR n.port_range @> CAST(:port AS int))
     AND n.alloc_period && tstzrange(CAST(:lo AS timestamptz), CAST(:hi AS timestamptz), '[]')
     AND (CAST(:proto AS int) IS NULL OR n.protocol IS NULL OR n.protocol = CAST(:proto AS int))
     AND (CAST(:op AS text) IS NULL OR o.code = CAST(:op AS text))
)
SELECT nat.*, s.id AS aaa_id, s.session_id, s.msisdn, s.imsi, s.imei, s.acct_start, s.acct_stop, s.last_interim,
       s.effective_end, s.ingest_batch_id AS aaa_batch_id, s.source_record_ref AS aaa_source_record_ref
  FROM nat
  LEFT JOIN LATERAL (
    SELECT * FROM (
      SELECT a.*, coalesce(a.acct_stop,
               (SELECT min(a2.acct_start) FROM aaa_session a2
                 WHERE a2.operator_id = a.operator_id AND a2.framed_ip = a.framed_ip
                   AND a2.acct_start > a.acct_start)) AS effective_end
        FROM aaa_session a
       WHERE a.operator_id = nat.operator_id AND a.framed_ip = CAST(nat.private_ip AS inet)
         AND a.acct_start <= CAST(:hi AS timestamptz)
    ) x
    WHERE x.effective_end IS NULL OR x.effective_end >= CAST(:lo AS timestamptz)
  ) s ON true
 ORDER BY nat.alloc_start, nat.id, s.acct_start
""")


class ResolveError(ValueError):
    pass


@dataclass
class Query:
    public_ip: str
    port: int | None
    timestamp: datetime
    tolerance_s: float | None = None
    protocol: int | None = None
    operator: str | None = None

    def validate(self) -> "Query":
        try:
            self.public_ip = str(ipaddress.ip_address(self.public_ip.strip()))
        except (ValueError, AttributeError):
            raise ResolveError(f"invalid public IP {self.public_ip!r}") from None
        if self.port is not None and not 0 <= self.port <= 65535:
            raise ResolveError("port must be 0-65535")
        if self.timestamp.tzinfo is None:
            raise ResolveError("timestamp must include a UTC offset")
        if self.tolerance_s is not None and not 0 <= self.tolerance_s <= MAX_TOLERANCE_S:
            raise ResolveError(f"tolerance must be 0-{MAX_TOLERANCE_S} seconds")
        if self.protocol is not None and not 0 <= self.protocol <= 255:
            raise ResolveError("protocol must be 0-255")
        return self


@dataclass
class Candidate:
    rank: int
    confidence: int
    factors: list[str]
    subscriber: dict
    nat: dict
    aaa: dict | None


@dataclass
class Resolution:
    query: dict
    status: str
    subscriber_count: int
    candidates: list[Candidate] = field(default_factory=list)
    explanation: str = ""


def _tolerance(conn: Connection, q: Query) -> float:
    if q.tolerance_s is not None:
        return float(q.tolerance_s)
    if q.operator:
        ms = conn.execute(text("SELECT clock_skew_tolerance_ms FROM operators WHERE code = :c"), {"c": q.operator}).scalar()
        if ms is None:
            raise ResolveError(f"unknown operator {q.operator!r}")
        return ms / 1000
    return (conn.execute(text("SELECT max(clock_skew_tolerance_ms) FROM operators")).scalar() or 2000) / 1000


def resolve(conn: Connection, q: Query) -> Resolution:
    q.validate()
    ts = q.timestamp.astimezone(timezone.utc)
    tol = _tolerance(conn, q)
    lo, hi = ts - timedelta(seconds=tol), ts + timedelta(seconds=tol)
    rows = conn.execute(SQL, {"ip": q.public_ip, "port": q.port, "lo": lo, "hi": hi, "proto": q.protocol,
                              "op": q.operator}).all()
    cands: list[Candidate] = []
    for r in rows:
        factors = []
        if q.port is None:
            factors.append("no_port")
        elif r.event_kind == "pba":
            factors.append("port_in_block")
        if not (r.alloc_start <= ts and (r.alloc_end is None or ts <= r.alloc_end)):
            factors.append("nat_edge_of_tolerance")
        if r.alloc_end is None:
            factors.append("allocation_open_ended")
        aaa = None
        if r.aaa_id is None:
            factors.append("no_aaa_session")
            subscriber = {"msisdn": None, "imsi": None, "imei": None, "private_ip": r.private_ip}
        else:
            if not (r.acct_start <= ts and (r.effective_end is None or ts <= r.effective_end)):
                factors.append("aaa_edge_of_tolerance")
            if r.acct_stop is None:
                factors.append("aaa_stop_missing")
            subscriber = {"msisdn": r.msisdn, "imsi": r.imsi, "imei": r.imei, "private_ip": r.private_ip}
            aaa = {"id": str(r.aaa_id), "session_id": r.session_id, "acct_start": r.acct_start, "acct_stop": r.acct_stop,
                   "last_interim": r.last_interim, "effective_end": r.effective_end,
                   "ingest_batch_id": str(r.aaa_batch_id), "source_record_ref": r.aaa_source_record_ref}
        nat = {"id": str(r.id), "operator": r.operator, "nat_device": r.nat_device, "realm": r.realm,
               "public_ip": r.public_ip, "port_start": r.port_start, "port_end": r.port_end,
               "private_ip": r.private_ip, "event_kind": r.event_kind, "alloc_start": r.alloc_start,
               "alloc_end": r.alloc_end, "ingest_batch_id": str(r.ingest_batch_id),
               "source_record_ref": r.source_record_ref}
        confidence = max(0, 100 - sum(FACTORS[f][0] for f in factors))
        cands.append(Candidate(0, confidence, factors, subscriber, nat, aaa))

    cands.sort(key=lambda c: (-c.confidence, c.nat["alloc_start"], c.nat["id"]))
    for i, c in enumerate(cands, 1):
        c.rank = i
    keys = {c.subscriber["msisdn"] or c.subscriber["imsi"] or f"unknown@{c.subscriber['private_ip']}" for c in cands}
    status = "none" if not keys else "unique" if len(keys) == 1 else "ambiguous"
    if status == "none":
        explanation = "No allocation of this public address matches the time window (and port, if given)."
    elif status == "ambiguous":
        explanation = (f"{len(keys)} different subscribers match. "
                       + ("A source port is required for a definitive answer on a shared CGNAT address."
                          if q.port is None else
                          "The port block was reassigned within the tolerance window; candidates are ranked."))
    else:
        explanation = "One subscriber matches." + (" No port was given, so this relies on only one allocation "
                                                    "being active." if q.port is None else "")
    query = {"public_ip": q.public_ip, "port": q.port, "timestamp": ts, "tolerance_s": tol, "protocol": q.protocol,
             "operator": q.operator}
    return Resolution(query, status, len(keys), cands, explanation)
