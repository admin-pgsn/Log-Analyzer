"""Analysis report for a case or one number (Requirement 12): PDF and XLSX with the audit trail.

The report collects the communication analyses already available in this module (frequency and duration, top contacts,
links with persons of interest, device associations, anomaly indicators), the analyst labels of the case and the audit
trail of the case. It is NOT an official or certified forensic report: development identity (no identity provider),
no signature process. The report states this, the period, the number and the rule that interpreted the numbers.
Integrity: the SHA-256 of the file is written to the audit store when it is generated (action ``report.export``).
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import psycopg

from app.cdr.db.audit_store import audit_connection
from app.cdr.core.analytics_config import Settings
from app.cdr.repositories import audit_repository
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.reporting.court_analysis_report import court_pdf
from app.cdr.reporting.renderers import Sheet, render_xlsx
from app.cdr.security.analyst_auth import Analyst
from app.cdr.services import (
    analysis_custody_service,
    anomalies_service,
    contacts_service,
    devices_service,
    frequency_service,
    label_service,
    links_service,
    search_service,
)

AUDIT_LIMIT = 200
RECORDS_LIMIT = 2000  # records listed with their start and end time (the Excel report); the PDF shows the first of them
TOP_CONTACTS = 25
DISCLAIMER = (
    "DEVELOPMENT REPORT - not an official or certified forensic report. The analyst identity is a development identity "
    "(no identity provider is integrated) and no approval or signature process exists. Results are indicators for "
    "analyst review, not conclusions; an observed association (shared device, common contact) is not proof of identity."
)
INTEGRITY = (
    "REPORT INTEGRITY: the SHA-256 of this file is recorded in the audit store when the report is generated (audit "
    "action report.export, parameter sha256). Verify a copy by hashing it and comparing with that audit event."
)


def build(conn: psycopg.Connection, analyst: Analyst, f: CdrFilters, focus: str | None, settings: Settings,
          max_ids: int, *, title: str | None = None) -> dict[str, Any]:
    """Collect every section as plain data."""
    freq = frequency_service.frequency(conn, f, focus, settings.timezone_name)
    contacts = contacts_service.top_contacts(conn, f, focus, TOP_CONTACTS, max_ids)
    links = (links_service.analyse_links(conn, f, entity=focus, entity_type="number", max_depth=2, max_nodes=200,
                                         max_ids=max_ids) if focus else None)
    devices = devices_service.device_associations(conn, f, number=focus, imei=None, max_ids=max_ids)
    anomalies = anomalies_service.detect(conn, f, focus=focus, tz=settings.tz,
                                         thresholds=replace(settings.anomaly), day_start=settings.day_start_hour,
                                         night_start=settings.night_start_hour)
    labels = label_service.list_labels(conn, f.case_id)
    # The records themselves, oldest first, with the call end: start + duration, derived by the data view (never from the local clock).
    record_filter = replace(f, number=focus) if focus and not f.number else f
    record_rows, record_total = search_service.export_rows(conn, record_filter, "start_timestamp", "asc", RECORDS_LIMIT)
    with audit_connection(conn) as store:
        events, total = audit_repository.list_events(store, f.case_id, AUDIT_LIMIT, 0)
        chain = analysis_custody_service.read_chain(store, f.case_id)
    custody = analysis_custody_service.summary(chain)
    return {
        "meta": {
            "title": (title or "CDR communication analysis report")[:200], "case_id": f.case_id,
            "number": focus or "(whole case)", "generated_at": datetime.now(UTC).isoformat(),
            "generated_by": analyst.analyst_id, "auth_mode": analyst.auth_mode,
            "period_from": f.start.isoformat() if f.start else "(not limited)",
            "period_to": f.end.isoformat() if f.end else "(not limited)",
            "display_timezone": settings.timezone_name, "display_timezone_label": settings.timezone_label, "msisdn_rule": settings.msisdn_rule_version,
        },
        "frequency": freq, "contacts": contacts, "links": links, "devices": devices, "anomalies": anomalies,
        "labels": labels, "audit": {"events": events, "total": total, "listed": len(events)},
        "custody": custody,
        "records": {
            "total": record_total, "listed": len(record_rows),
            "rows": [{
                "record_id": r.get("record_id"), "a_party": r.get("a_party"), "b_party": r.get("b_party"),
                "start": r.get("start_timestamp"), "end": r.get("end_timestamp"), "duration_seconds": r.get("duration_seconds"),
                "call_type": r.get("call_type"), "direction": r.get("direction"),
            } for r in record_rows],
        },
    }


def _t(value: Any) -> str:
    return "" if value is None else str(value)


def to_lines(r: dict[str, Any]) -> list[str]:
    m, fr = r["meta"], r["frequency"]
    t, d = fr["totals"], fr["duration"]
    out = [DISCLAIMER, "", f"Case: {m['case_id']}   Number: {m['number']}   Period: {m['period_from']} - {m['period_to']}",
           f"Generated: {m['generated_at']} by {m['generated_by']} (auth mode: {m['auth_mode']})",
           f"Display time zone: {m['display_timezone']}   Number rule: {m['msisdn_rule']}", "", "FREQUENCY AND DURATION",
           f"  Records: {t['total_records']}   Calls in/out: {t['incoming_calls']}/{t['outgoing_calls']}   "
           f"SMS in/out: {t['incoming_sms']}/{t['outgoing_sms']}   Data: {t['data_records']}",
           f"  First record: {_t(t['first_record_at'])}   Last record: {_t(t['last_record_at'])}",
           f"  Call duration: total {d['total_call_duration_seconds']} s, average {_t(d['average_call_duration_seconds'])} s, "
           f"median {_t(d['median_call_duration_seconds'])} s, max {_t(d['max_call_duration_seconds'])} s"]
    for key, peak in fr["peaks"].items():
        if key != "weekday_distribution" and peak:
            out.append(f"  {peak['label']}: {', '.join(map(str, peak['values']))} ({peak['count']} records)")
    out += ["", f"TOP CONTACTS (first {TOP_CONTACTS})"]
    for c in r["contacts"]["contacts"]:
        out.append(f"  {c['contact_number']}: {c['total_count']} records (calls {c['call_count']}, SMS {c['sms_count']}, "
                   f"{c['total_duration_seconds']} s); {_t(c['first_observed'])} - {_t(c['last_observed'])}")
    if r["links"]:
        lk = r["links"]
        out += ["", f"LINKS OF {m['number']} (direct {len(lk['direct_relationships'])}, inferred {len(lk['inferred_relationships'])})"]
        for p in lk["direct_relationships"][:40]:
            out.append(f"  {p['source']} -> {p['target']} [{p['relationship_type']}] {p['strength']} records")
        for p in lk["inferred_relationships"][:40]:
            out.append(f"  inferred {p['target']} [{p['relationship_type']}] via {' > '.join(p['path'])}")
        out += ["  LINKED PERSONS OF INTEREST (analyst-labelled numbers)"]
        out += [f"    {p['value']} labelled {p['analyst_label']}: {p['observation']} {p['relationship_type']}, depth {p['depth']}"
                for p in lk["persons_of_interest"]] or ["    (none connected within 2 hops)"]
    out += ["", "DEVICE ASSOCIATIONS (IMEI / IMSI recorded with each number)"]
    for n in r["devices"]["number_to_imeis"][:60]:
        out.append(f"  {n['number']}: {n['imei_count']} IMEI(s), {n['imsi_count']} IMSI(s)")
    out += ["", f"ANOMALY INDICATORS ({len(r['anomalies']['findings'])})"]
    for a in r["anomalies"]["findings"][:60]:
        out.append(f"  [{a['severity']}] {a['title']} ({a['supporting_record_count']} records): {a['detection_reason']}")
    out += ["", f"ANALYST LABELS IN THIS CASE ({len(r['labels'])})"]
    out += [f"  {x['number']}: {x['label']} (by {x['set_by']})" for x in r["labels"]] or ["  (none)"]
    au = r["audit"]
    out += ["", f"AUDIT TRAIL (events recorded for this case; {au['listed']} of {au['total']} listed, newest first)"]
    out += [f"  {_t(e['occurred_at'])}  {e['action_type']}  by {e['analyst_id']}  [{e['outcome']}]  {e['resource']}" for e in au["events"]] \
        or ["  (no events)"]
    if au["total"] > au["listed"]:
        out.append(f"  NOTE: {au['total'] - au['listed']} older audit events are not listed.")
    out += ["", INTEGRITY]
    return out


def to_sheets(r: dict[str, Any]) -> list[Sheet]:
    m, fr = r["meta"], r["frequency"]
    sheets: list[Sheet] = [
        ("Report", [["Field", "Value"]] + [[k, _t(v)] for k, v in m.items()] + [["disclaimer", DISCLAIMER], ["integrity", INTEGRITY]]),
        ("Frequency", [["Measure", "Value"]] + [[k, _t(v)] for k, v in fr["totals"].items()]
         + [[f"duration.{k}", _t(v)] for k, v in fr["duration"].items() if k != "basis"]
         + [[f"peak.{k}", ", ".join(map(str, v["values"])) + f" ({v['count']})"] for k, v in fr["peaks"].items()
            if k != "weekday_distribution" and v]),
        ("Daily", [["date", "total", "incoming", "outgoing", "unknown_direction"]]
         + [[x.get("period"), x.get("total"), x.get("incoming"), x.get("outgoing"), x.get("unknown_direction")] for x in fr["daily"]]),
        ("Hourly", [["hour", "records"]] + [[x["label"], x["total"]] for x in fr["hourly"]]),
        ("Contacts", [["contact", "records", "outgoing", "incoming", "unknown", "calls", "sms", "duration_s", "first", "last", "record_ids"]]
         + [[c["contact_number"], c["total_count"], c["outgoing_count"], c["incoming_count"], c["unknown_direction_count"],
             c["call_count"], c["sms_count"], c["total_duration_seconds"], _t(c["first_observed"]), _t(c["last_observed"]),
             " ".join(c["supporting_record_ids"])] for c in r["contacts"]["contacts"]]),
    ]
    if r["links"]:
        lk = r["links"]
        sheets.append(("Links", [["kind", "from", "to", "relationship", "depth", "strength", "path", "first", "last", "record_ids", "caveat"]]
                       + [["direct", p["source"], p["target"], p["relationship_type"], p["traversal_depth"], p["strength"], "",
                           _t(p["first_observed"]), _t(p["last_observed"]), " ".join(p["supporting_record_ids"]), _t(p["caveat"])]
                          for p in lk["direct_relationships"]]
                       + [["inferred", p["source"], p["target"], p["relationship_type"], p["traversal_depth"], p["strength"],
                           " > ".join(p["path"]), _t(p["first_observed"]), _t(p["last_observed"]),
                           " ".join(p["supporting_record_ids"]), _t(p["caveat"])] for p in lk["inferred_relationships"]]))
        sheets.append(("PersonsOfInterest", [["number", "label", "note", "connected", "relationship", "depth", "path", "strength", "record_ids"]]
                       + [[p["value"], p["analyst_label"], _t(p["analyst_label_note"]), p["observation"], p["relationship_type"],
                           p["depth"], " > ".join(p["path"]), p["strength"], " ".join(p["supporting_record_ids"])]
                          for p in lk["persons_of_interest"]]))
    sheets.append(("Devices", [["number", "imei_count", "imsi_count", "imeis", "imsis"]]
                   + [[n["number"], n["imei_count"], n["imsi_count"], ", ".join(i["value"] for i in n["imeis"]),
                       ", ".join(i["value"] for i in n["imsis"])] for n in r["devices"]["number_to_imeis"]]))
    sheets.append(("Anomalies", [["severity", "type", "title", "entity", "records", "detection_reason", "record_ids"]]
                   + [[a["severity"], a["anomaly_type"], a["title"], _t((a.get("entity") or {}).get("value")),
                       a["supporting_record_count"], a["detection_reason"], " ".join(a["supporting_record_ids"])]
                      for a in r["anomalies"]["findings"]]))
    rec = r.get("records") or {"rows": [], "total": 0, "listed": 0}
    sheets.append(("Records", [["record_id", "a_party", "b_party", "start_utc", "end_utc", "duration_s", "call_type", "direction"]]
                   + [[x["record_id"], _t(x["a_party"]), _t(x["b_party"]), _t(x["start"]), _t(x["end"]) or "not derivable",
                       _t(x["duration_seconds"]), _t(x["call_type"]), _t(x["direction"])] for x in rec["rows"]]
                   + [["NOTE", "End = start + duration. It is empty when the start time in UTC is unknown (the source time zone was not "
                       "confirmed at import) or the record has no duration."]]
                   + ([["NOTE", f"{rec['total'] - rec['listed']} further records are not listed."]] if rec["total"] > rec["listed"] else [])))
    cu = r.get("custody") or {}
    sheets.append(("AnalysisCustody", [["Measure", "Value"],
                                       ["chain_verified", _t(cu.get("verified"))], ["events", _t(cu.get("events"))],
                                       ["first_event_at", _t(cu.get("first_event_at"))], ["last_event_at", _t(cu.get("last_event_at"))],
                                       ["head_hash_sha256", _t(cu.get("head_hash"))],
                                       ["note", "Hash-linked record of the searches, analyses, exports and labels of this case up to the "
                                        "moment this report was generated. Read it, with each event, at /analytics/custody-chain."]]))
    sheets.append(("Labels", [["number", "label", "note", "set_by", "set_at"]]
                   + [[x["number"], x["label"], _t(x["note"]), x["set_by"], _t(x["set_at"])] for x in r["labels"]]))
    au = r["audit"]
    sheets.append(("AuditTrail", [["occurred_at", "action", "analyst", "auth_mode", "outcome", "resource", "result_count", "event_id"]]
                   + [[_t(e["occurred_at"]), e["action_type"], e["analyst_id"], e["auth_mode"], e["outcome"], e["resource"],
                       _t(e["result_count"]), e["event_id"]] for e in au["events"]]
                   + ([["NOTE", f"{au['total'] - au['listed']} older audit events are not listed."]] if au["total"] > au["listed"] else [])))
    return sheets


def render(report: dict[str, Any], fmt: str) -> bytes:
    if fmt == "xlsx":
        return render_xlsx(to_sheets(report))
    return court_pdf(report, DISCLAIMER, INTEGRITY)
