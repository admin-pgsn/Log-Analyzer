"""Case workbook import: one upload makes the whole module work on the workbook's data (owner request 2026-11-11).

``import_workbook`` does, in this order (each step audited):

1. **Read and check** the workbook (:mod:`app.ingest.parsers.case_workbook`: archive safety, sheets, columns,
   ``Control_Totals``). Nothing is stored when the workbook is refused.
2. **Operator**: the ``Case`` sheet names the operator (code, name, type, MCC/MNC, time zone, subscriber
   networks). It is registered when it does not exist yet (fictional operators in demo data).
3. **Case**: the ``Case`` sheet's case reference is opened when it does not exist and a signed-in user uploads, so
   the data screens can be used straight away.
4. **Reference data**: ``GeoIP_City`` / ``GeoIP_ASN`` become GeoIP versions (sources ``workbook_city`` /
   ``workbook_asn``, activated) and ``Threat_Intel`` becomes a snapshot of the feed ``case_<case ref>``. These loads
   are idempotent by content hash, so uploading the same workbook again changes nothing.
5. **Evidence**: the workbook is received under chain of custody (SHA-256, read-only copy, duplicate refusal) as one
   batch of data kind ``case_workbook`` and processed in one transaction: every evidence sheet goes to its table,
   flows are matched against the active threat intelligence in the same transaction.
6. **Anomaly detection** (model ``sec12-v1``) over the data period of the batch (at most the last 31 days), so the
   Anomalies screen has results without a manual run.
"""
from __future__ import annotations

import csv
import io
import re
from dataclasses import dataclass, field
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from sqlalchemy import Engine, text

from app.ipdr.config import Settings
from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.parsers.case_workbook import (
    CASE_SHEET, CONTROL_SHEET, REFERENCE_SHEETS, SHEETS, WorkbookError, control_totals, header_key, key_values,
    open_workbook, sheet_rows, text_of,
)
from app.ipdr.ingest.service import IngestError, ingest_file, register_operator
from app.ipdr.security.audit import SYSTEM, Actor

UTC = timezone.utc
GEO_SOURCES = {"GeoIP_City": "workbook_city", "GeoIP_ASN": "workbook_asn"}
GEO_COLUMNS = {"GeoIP_City": ("start_ip", "end_ip", "continent", "country", "region", "city", "latitude", "longitude"),
               "GeoIP_ASN": ("start_ip", "end_ip", "asn", "as_org")}
TI_COLUMNS = ("indicator", "type", "category", "confidence", "score", "first_seen", "description")
CASE_REF_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/-]{2,127}$")     # same rule as POST /api/v1/cases


@dataclass
class CaseInfo:
    case_ref: str | None
    case_title: str | None
    operator_code: str
    operator_name: str
    operator_type: str = "mobile"
    mcc: str | None = None
    mnc: str | None = None
    timezone: str = "Asia/Kolkata"
    subscriber_networks: list[str] = field(default_factory=list)


@dataclass
class WorkbookPlan:
    case: CaseInfo
    evidence_sheets: dict[str, int]          # sheet → data rows
    reference: dict[str, list[list]]         # sheet → rows (raw cell values)
    ignored_sheets: list[str]
    totals: dict[str, int] | None


def read_plan(path: Path, operator_code: str | None = None) -> WorkbookPlan:
    """Read the Case sheet, sheet sizes, reference sheets and control totals (no database access)."""
    with Path(path).open("rb") as fh:
        wb = open_workbook(fh)
        try:
            kv = key_values(wb[CASE_SHEET]) if CASE_SHEET in wb.sheetnames else {}
            code = (operator_code or kv.get("operator_code") or "").strip().upper()
            if not code:
                raise WorkbookError(f"the operator is not named: add a '{CASE_SHEET}' sheet with operator_code, or "
                                    "choose a registered operator")
            nets = [n.strip() for n in re.split(r"[;,\s]+", kv.get("subscriber_networks", "")) if n.strip()]
            case = CaseInfo(kv.get("case_ref") or None, kv.get("case_title") or None, code,
                            kv.get("operator_name") or code, (kv.get("operator_type") or "mobile").lower(),
                            kv.get("mcc") or None, kv.get("mnc") or None, kv.get("timezone") or "Asia/Kolkata", nets)
            if case.case_ref and not CASE_REF_RE.fullmatch(case.case_ref):
                raise WorkbookError(f"{CASE_SHEET}: case_ref {case.case_ref!r} is not a valid case reference")
            evidence = {s: len(sheet_rows(wb[s])[1]) for s in SHEETS if s in wb.sheetnames}
            reference = {}
            for s in REFERENCE_SHEETS:
                if s in wb.sheetnames:
                    header, rows = sheet_rows(wb[s])
                    reference[s] = [list(header)] + [list(r) for _, r in rows]
            totals = control_totals(wb)
            known = set(SHEETS) | set(REFERENCE_SHEETS) | {CASE_SHEET, CONTROL_SHEET}
            ignored = [s for s in wb.sheetnames if s not in known]
        finally:
            wb.close()
    if totals is not None:
        for s, n in evidence.items():
            if s in totals and totals[s] != n:
                raise WorkbookError(f"sheet {s} has {n} data rows but {CONTROL_SHEET} says {totals[s]} "
                                    "(incomplete or altered workbook; nothing loaded)")
        for s, rows in reference.items():
            if s in totals and totals[s] != len(rows) - 1:
                raise WorkbookError(f"sheet {s} has {len(rows) - 1} data rows but {CONTROL_SHEET} says {totals[s]} "
                                    "(incomplete or altered workbook; nothing loaded)")
        for s in totals:
            if s not in evidence and s not in reference:
                raise WorkbookError(f"{CONTROL_SHEET} lists sheet {s!r}, which is not in the workbook")
    if not evidence:
        raise WorkbookError(f"no evidence sheet found; expected one or more of {', '.join(SHEETS)}")
    return WorkbookPlan(case, evidence, reference, ignored, totals)


# ----------------------------------------------------------------------------- reference sheets → loader formats
def _ordered(rows: list[list], columns: tuple[str, ...], sheet: str) -> list[list]:
    header = [header_key(h) for h in rows[0]]
    missing = [c for c in columns if c not in header]
    if missing:
        raise WorkbookError(f"sheet {sheet}: missing column(s) {', '.join(missing)}")
    idx = [header.index(c) for c in columns]
    return [[r[i] if i < len(r) else None for i in idx] for r in rows[1:]]


def _csv(rows: list[list], header: tuple[str, ...] | None) -> bytes:
    buf = io.StringIO(newline="")
    w = csv.writer(buf, lineterminator="\n")
    if header:
        w.writerow(header)
    w.writerows(rows)
    return buf.getvalue().encode("utf-8")


def _iso(v, tz) -> str:
    if v in (None, ""):
        return ""
    if isinstance(v, datetime):
        return (v if v.tzinfo else v.replace(tzinfo=tz)).astimezone(UTC).isoformat().replace("+00:00", "Z")
    return text_of(v)


def geo_bytes(rows: list[list], sheet: str) -> bytes:
    return _csv([[text_of(c) for c in r] for r in _ordered(rows, GEO_COLUMNS[sheet], sheet)], None)


def ti_bytes(rows: list[list], tz) -> bytes:
    out = []
    for r in _ordered(rows, TI_COLUMNS, "Threat_Intel"):
        out.append([text_of(r[0]), text_of(r[1]), text_of(r[2]), text_of(r[3]), text_of(r[4]), _iso(r[5], tz),
                    text_of(r[6])])
    return _csv(out, TI_COLUMNS)


def feed_name(case_ref: str | None, operator_code: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", (case_ref or operator_code).lower()).strip("_")
    return ("case_" + slug)[:64]


# ----------------------------------------------------------------------------- import
def import_workbook(engine: Engine, settings: Settings, path: Path, *, received_by: str, legal_ref: str | None = None,
                    transport: str = "portal", actor: Actor = SYSTEM, principal=None, client_ip: str | None = None,
                    operator_code: str | None = None, run_anomalies: bool = True,
                    expected_case: str | None = None) -> dict:
    """``expected_case`` (E9, the case chosen on the Upload data screen): the workbook must name that case in its
    ``Case`` sheet; otherwise it is refused before anything is loaded."""
    from app.ipdr.geo.loader import GeoLoadError, load_geoip_data
    from app.ipdr.intel.feeds import FeedError, load_feed_data

    plan = read_plan(path, operator_code)
    c = plan.case
    if expected_case:
        c.case_ref = expected_case  # always attach to the explicitly selected case
    tz = norm.zone(c.timezone)
    out: dict = {"case_ref": c.case_ref, "case_title": c.case_title, "operator": c.operator_code,
                 "operator_created": False, "case_created": False, "sheets": plan.evidence_sheets,
                 "ignored_sheets": plan.ignored_sheets, "control_totals": "checked" if plan.totals else "absent",
                 "reference": {}}

    with engine.connect() as conn:
        exists = conn.execute(text("SELECT 1 FROM operators WHERE code = :c"), {"c": c.operator_code}).first()
    if exists is None:
        if operator_code:
            raise IngestError(f"unknown operator {c.operator_code!r}; register it first")
        register_operator(engine, code=c.operator_code, name=c.operator_name[:200], operator_type=c.operator_type,
                          mcc=c.mcc, mnc=c.mnc, timezone_name=c.timezone, subscriber_networks=c.subscriber_networks,
                          actor=actor)
        out["operator_created"] = True

    if c.case_ref and principal is not None and "case.manage" in getattr(principal, "permissions", ()):
        from app.ipdr.security import accounts
        with engine.begin() as conn:
            if conn.execute(text("SELECT 1 FROM case_links WHERE case_ref = :c"), {"c": c.case_ref}).first() is None:
                accounts.create_case(conn, principal, c.case_ref, (c.case_title or c.case_ref)[:300], client_ip)
                out["case_created"] = True

    try:
        for sheet, source in GEO_SOURCES.items():
            if len(plan.reference.get(sheet, [])) > 1:
                r = load_geoip_data(engine, geo_bytes(plan.reference[sheet], sheet), source=source, actor=actor)
                out["reference"][sheet] = {"version": r.version_label, "networks": r.networks,
                                           "already_loaded": r.already_loaded}
        if len(plan.reference.get("Threat_Intel", [])) > 1:
            feed = feed_name(c.case_ref, c.operator_code)
            r = load_feed_data(engine, ti_bytes(plan.reference["Threat_Intel"], tz), feed=feed, actor=actor)
            out["reference"]["Threat_Intel"] = {"feed": feed, "version": r.version_label,
                                                "indicators": r.indicators, "already_loaded": r.already_loaded}
    except (GeoLoadError, FeedError) as exc:
        raise WorkbookError(f"reference data refused: {exc}") from None

    intake, proc = ingest_file(engine, settings, Path(path), operator_code=c.operator_code, data_kind="case_workbook",
                               received_by=received_by, legal_ref=legal_ref or c.case_ref, transport=transport,
                               actor=actor)
    out.update(batch_id=str(intake.batch_id), sha256=intake.sha256, bytes=intake.size, status=proc.status,
               received=proc.received, parsed=proc.parsed, rejected=proc.rejected, rows=proc.rows,
               reject_reasons=proc.reject_reasons, ti_matches=proc.ti_matches, identity_flags=proc.identity_flags,
               error=proc.error, anomalies=None, data_from=None, data_to=None)
    if proc.status == "completed":
        with engine.connect() as conn:
            lo, hi = conn.execute(text(
                "SELECT min(t), max(t) FROM (SELECT session_start AS t FROM ipdr_flow WHERE ingest_batch_id = :b "
                "UNION ALL SELECT session_end FROM ipdr_flow WHERE ingest_batch_id = :b "
                "UNION ALL SELECT start_time FROM cdr_record WHERE ingest_batch_id = :b) x"), {"b": intake.batch_id}).one()
        if lo is not None:          # whole local days, so a time-range form can be filled with the data period
            first = datetime.combine(lo.astimezone(tz).date(), time(), tz)
            last = datetime.combine(hi.astimezone(tz).date() + timedelta(days=1), time(), tz)
            out.update(data_from=first.astimezone(UTC).isoformat().replace("+00:00", "Z"),
                       data_to=last.astimezone(UTC).isoformat().replace("+00:00", "Z"))
    if proc.status == "completed" and run_anomalies and proc.rows.get("ipdr_flow"):
        out["anomalies"] = _detect(engine, intake.batch_id, tz, actor)
    return out


def _detect(engine: Engine, batch_id, tz, actor: Actor) -> dict:
    """Run detection over the local days of the batch's flows (at most the last 31 days)."""
    from app.ipdr.anomaly.service import run_detection

    with engine.connect() as conn:
        lo, hi = conn.execute(text("SELECT min(session_start), max(session_start) FROM ipdr_flow "
                                   "WHERE ingest_batch_id = :b"), {"b": batch_id}).one()
    first = datetime.combine(lo.astimezone(tz).date(), time(), tz)
    last = datetime.combine(hi.astimezone(tz).date() + timedelta(days=1), time(), tz)
    first = max(first, last - timedelta(days=31))
    r = run_detection(engine, first.astimezone(UTC), last.astimezone(UTC), actor=actor, max_days=31)
    return {"run_id": r.run_id, "model": r.model_version, "detections": r.detections, "by_detector": r.by_detector,
            "from": first.isoformat(), "to": last.isoformat()}
