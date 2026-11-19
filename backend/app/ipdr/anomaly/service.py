"""Detection runs (load → detect → store) and triage.

* ``run_detection``: loads every flow from ``history_days`` before the range to one day after it, with
  the subject identity (flow record, else the covering AAA session; SEC-08 rule), destination geo
  (active GeoIP datasets; SEC-10) and TI categories (SEC-09 matches). It runs
  ``app.analytics.anomaly.detect`` and stores the run and its detections in one transaction.
  Detections are keyed by (detector, model version, subject, feature, window start), so a re-run with
  the same model adds only new detections and keeps the triage state of existing ones.
* ``triage``: status change ``new → acknowledged | dismissed | escalated`` (or between the last three),
  with the user, time and a note (required for dismiss/escalate). The API audits it.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from sqlalchemy import Engine, text

from app.ipdr.analytics.anomaly import DETECTORS, MODEL_VERSION, Detection, FlowRow, Params, detect
from app.ipdr.analytics.geodata import lateral_sql, versions
from app.ipdr.analytics.search import AAA_COVERS, SearchError
from app.ipdr.ingest import normalize as norm
from app.ipdr.security import audit
from app.ipdr.security.audit import SYSTEM, Actor

UTC = timezone.utc
LOCK_KEY = 7302026012
TRIAGE_STATES = ("acknowledged", "dismissed", "escalated")


@dataclass
class RunResult:
    run_id: int
    model_version: str
    detections: int
    inserted: int
    by_detector: dict = field(default_factory=dict)
    rows_analysed: int = 0
    geo_available: bool = False


def load_rows(conn, lo: datetime, hi: datetime) -> tuple[list[FlowRow], bool]:
    geo = versions(conn)
    tzs = {r.id: norm.zone(r.timezone) for r in conn.execute(text("SELECT id, timezone FROM operators"))}
    rows = conn.execute(text(f"""
        SELECT f.session_start, f.operator_id, host(f.subscriber_ip) AS sip, host(f.dst_ip) AS dst, f.bytes_up,
               f.bytes_down, f.protocol, f.dst_port, coalesce(f.msisdn, a.msisdn) AS msisdn,
               coalesce(f.imsi, a.imsi) AS imsi, gc.country_code, ga.asn,
               (SELECT array_agg(DISTINCT m.category) FROM ti_match m
                 WHERE m.event_id = f.event_id AND m.session_start = f.session_start) AS ti
          FROM ipdr_flow f
          LEFT JOIN LATERAL (SELECT a.msisdn, a.imsi FROM aaa_session a
                              WHERE f.attribution = 'none' AND {AAA_COVERS.format(f='f')}
                              ORDER BY a.acct_start DESC LIMIT 1) a ON true
          {lateral_sql('f.dst_ip')}
         WHERE f.session_start >= :lo AND f.session_start < :hi"""),
        {"lo": lo, "hi": hi, "gcv": geo["city"]["id"] if geo["city"] else None,
         "gav": geo["asn"]["id"] if geo["asn"] else None})
    out = []
    for r in rows:
        stype, sval = ("msisdn", r.msisdn) if r.msisdn else ("imsi", r.imsi) if r.imsi else ("subscriber_ip", r.sip)
        out.append(FlowRow(r.session_start, r.operator_id, tzs[r.operator_id], stype, sval, r.dst, r.bytes_up,
                           r.bytes_down, r.protocol, r.dst_port, r.country_code, r.asn, frozenset(r.ti or ())))
    return out, geo["city"] is not None and geo["asn"] is not None


def run_detection(engine: Engine, time_from: datetime, time_to: datetime, *, detectors: list[str] | None = None,
                  params: Params = Params(), actor: Actor = SYSTEM, max_days: int = 31) -> RunResult:
    if time_from.tzinfo is None or time_to.tzinfo is None:
        raise SearchError("time_from and time_to must include a UTC offset")
    if time_to <= time_from:
        raise SearchError("time_to must be after time_from")
    if time_to - time_from > timedelta(days=max_days):
        raise SearchError(f"a run covers at most {max_days} days")
    dets = tuple(sorted(set(detectors or DETECTORS), key=DETECTORS.index)) if detectors else DETECTORS
    bad = [d for d in dets if d not in DETECTORS]
    if bad:
        raise SearchError(f"detectors: unknown {bad}; allowed {list(DETECTORS)}")
    started = datetime.now(UTC)
    lo = time_from - timedelta(days=params.history_days + 1)
    hi = time_to + timedelta(days=1)
    with engine.connect() as conn:
        rows, geo_ok = load_rows(conn, lo, hi)
    found: list[Detection] = detect(rows, time_from, time_to, params, dets, geo_available=geo_ok)
    by_detector: dict[str, int] = {}
    for d in found:
        by_detector[d.detector] = by_detector.get(d.detector, 0) + 1
    with engine.begin() as conn:
        conn.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": LOCK_KEY})
        existing = {tuple(r) for r in conn.execute(text(
            "SELECT detector, subject_type, subject_value, feature, window_start FROM anomaly "
            "WHERE model_version = :m AND window_start >= :lo AND window_start < :hi"),
            {"m": MODEL_VERSION, "lo": lo, "hi": hi})}
        new = [d for d in found if d.key not in existing]
        run_id = conn.execute(text(
            "INSERT INTO anomaly_run (model_version, time_from, time_to, detectors, parameters, started_by, started_at, "
            "detections, inserted) VALUES (:m, :f, :t, :d, CAST(:p AS jsonb), :by, :s, :n, :i) RETURNING id"),
            {"m": MODEL_VERSION, "f": time_from, "t": time_to, "d": list(dets),
             "p": json.dumps({**params.as_dict(), "geo_available": geo_ok}), "by": actor.username[:64], "s": started,
             "n": len(found), "i": len(new)}).scalar_one()
        if new:
            conn.execute(text(
                "INSERT INTO anomaly (detector, model_version, subject_type, subject_value, operator_id, window_start, "
                "window_end, feature, baseline_median, baseline_mad, observed, robust_z, score, explanation, run_id, details) "
                "VALUES (:detector, :m, :st, :sv, :op, :w0, :w1, :feature, :med, :mad, :obs, :z, :score, :expl, :run, "
                "CAST(:details AS jsonb))"),
                [{"detector": d.detector, "m": MODEL_VERSION, "st": d.subject_type, "sv": d.subject_value[:64],
                  "op": d.operator_id, "w0": d.window_start, "w1": d.window_end, "feature": d.feature[:64],
                  "med": d.baseline_median, "mad": d.baseline_mad, "obs": d.observed, "z": d.robust_z, "score": d.score,
                  "expl": d.explanation, "run": run_id, "details": json.dumps(d.details, default=str)} for d in new])
        audit.append(conn, actor, "anomaly.run", target_type="anomaly_run", target_ref=str(run_id),
                     details={"model_version": MODEL_VERSION, "time_from": time_from.isoformat(),
                              "time_to": time_to.isoformat(), "detectors": list(dets), "rows_analysed": len(rows),
                              "detections": len(found), "inserted": len(new), "by_detector": by_detector,
                              "geo_available": geo_ok})
    return RunResult(run_id, MODEL_VERSION, len(found), len(new), by_detector, len(rows), geo_ok)


def triage(conn, anomaly_id: int, status: str, note: str | None, user_id: int | None) -> tuple[str, str]:
    """Returns (old_status, new_status); raises SearchError on an invalid change."""
    if status not in TRIAGE_STATES:
        raise SearchError(f"status must be one of {list(TRIAGE_STATES)}")
    note = (note or "").strip() or None
    if status in ("dismissed", "escalated") and (note is None or len(note) < 10):
        raise SearchError("a note of at least 10 characters is required to dismiss or escalate")
    row = conn.execute(text("SELECT status FROM anomaly WHERE id = :i FOR UPDATE"), {"i": anomaly_id}).first()
    if row is None:
        raise LookupError(f"no anomaly {anomaly_id}")
    if row.status == status:
        raise SearchError(f"anomaly is already {status}")
    conn.execute(text("UPDATE anomaly SET status = :s, triaged_by = :u, triaged_at = now(), triage_note = :n "
                      "WHERE id = :i"), {"s": status, "u": user_id, "n": note, "i": anomaly_id})
    return row.status, status
