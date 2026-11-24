# ruff: noqa: E501  (report prose and layout constants; same exemption as renderers.py)
"""Court-format layout of the D2 communication analysis report (PDF).

Structure (numbered, with a contents page and bookmarks): cover, 1 purpose and scope, 2 particulars, 3 method and definitions,
4 observed data, 5 derived analysis, 6 limitations and warnings, 7 audit trail, 8 report integrity and verification,
9 electronic-record certificate (template), 10 review and signature.

What this module does NOT do: certify, sign or approve anything. The report is always marked UNSIGNED; sections 9 and 10 are blank forms
for the responsible officer. The SHA-256 of the finished file cannot be printed inside the file itself, so section 8 says where it is
recorded (audit action ``report.export``) and how to check a copy. Nothing is reconstructed: the audit trail is listed exactly as the
audit store returned it, and a cut list is stated. The page layout engine is the same dependency-free one the location module uses
(``court_pdf`` / ``font_metrics``).
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.cdr.reporting.court_pdf import Mono, PdfMeta, Writer, build_pdf

DAILY_SHOWN = 62
CONTACTS_SHOWN = 25
LINKS_SHOWN = 40
DEVICES_SHOWN = 60
ANOMALIES_SHOWN = 60
RECORDS_SHOWN = 100

DEFINITIONS = [
    ("Call detail record (CDR)", "A record kept by a telecom operator for one communication event (call, SMS or data session): who, when, how long, which network cell served it."),
    ("Observed", "Facts counted directly from the stored source records (section 4)."),
    ("Derived", "Results produced by the named analysis rules from the observed data (section 5). They are investigative indicators that need analyst review. They are not conclusions."),
    ("Direction", "Incoming and outgoing are relative to the number a record belongs to. A record whose direction the source did not state is counted as unknown, never guessed."),
    ("Link, direct and inferred", "A direct link is communication observed in the records. An inferred link only shows that a chain of observations connects two numbers; it is not evidence of a direct relationship."),
    ("Shared device or SIM", "An IMEI or IMSI recorded with more than one number (or a number with more than one IMEI) is an observation. It is not proof that one person used them."),
    ("Analyst label", "Suspect, associate or person of interest is the analyst's own designation recorded in the system. The records do not prove it."),
    ("Times", "Timestamps are shown in the display time zone of the system with their offset. The generation time is also shown in UTC and in the display time zone named in section 2."),
]

LIMITATIONS = [
    "Development report: the analyst identity is a development identity (no identity provider is integrated) and no approval or signature process exists.",
    "Results are indicators for analyst review, not conclusions. An observed association (shared device, common contact) is not proof of identity.",
    "Only records already imported into the system are analysed. A record missing from the import is missing from every figure in this report.",
    "Phone numbers are interpreted by the number rule named in section 2; a value that does not fit the rule is not counted as a number.",
    "Tower-based location is not part of this report; see the location investigation report for tower sites and movement.",
]


def _s(value: object) -> str:
    return "-" if value is None or value == "" else str(value)


def _when(value: object) -> str:
    return _s(value).replace("T", " ")


def _instant(iso: str) -> datetime:
    parsed = datetime.fromisoformat(iso)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _stamp(value: object) -> str:
    """An event time to the second, in UTC."""
    try:
        parsed = value if isinstance(value, datetime) else _instant(str(value))
        parsed = parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)
        return f"{parsed.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"
    except ValueError:
        return _when(value)


def content_digest(report: dict[str, Any]) -> str:
    """SHA-256 of the canonical analysis data (not of the PDF file): lets a reader check the figures independently of the layout."""
    m, fr = report["meta"], report["frequency"]
    basis = {
        "case_id": m["case_id"],
        "number": m["number"],
        "period_from": m["period_from"],
        "period_to": m["period_to"],
        "msisdn_rule": m["msisdn_rule"],
        "totals": fr["totals"],
        "duration": {k: v for k, v in fr["duration"].items() if k != "basis"},
        "contacts": [(c["contact_number"], c["total_count"]) for c in report["contacts"]["contacts"]],
        "anomalies": [(a["anomaly_type"], a["severity"], a["supporting_record_count"]) for a in report["anomalies"]["findings"]],
        "labels": [(x["number"], x["label"]) for x in report["labels"]],
        "audit_total": report["audit"]["total"],
    }
    return hashlib.sha256(json.dumps(basis, sort_keys=True, default=str, separators=(",", ":")).encode()).hexdigest()


def report_reference(meta: dict[str, Any]) -> str:
    when = _instant(meta["generated_at"]).astimezone(UTC)
    return f"D2-{meta['case_id']}-{when:%Y%m%dT%H%M%SZ}"


def court_pdf(report: dict[str, Any], disclaimer: str, integrity: str) -> bytes:
    meta, fr = report["meta"], report["frequency"]
    totals, dur = fr["totals"], fr["duration"]
    generated = _instant(meta["generated_at"])
    local = ZoneInfo(meta["display_timezone"])  # the display zone and its label come from the country profile, never from this module
    label = str(meta.get("display_timezone_label") or meta["display_timezone"])
    reference = report_reference(meta)
    digest = content_digest(report)
    au = report["audit"]
    links = report["links"]
    scope = meta["number"]
    period = f"{_when(meta['period_from'])}  to  {_when(meta['period_to'])}"
    pdf_meta = PdfMeta(
        title=f"{meta['title']} - {reference}",
        author=str(meta["generated_by"]),
        subject=f"CDR communication analysis report, case {meta['case_id']}",
        keywords="CDR, call detail records, communication analysis, case " + str(meta["case_id"]),
        created=generated,
        header_left="CONFIDENTIAL - FOR OFFICIAL USE",
        header_right=f"Case {meta['case_id']}   |   Ref {reference}",
        footer_left="Unsigned system-generated report. Not certified until reviewed and signed (sections 9 and 10).",
    )
    particulars = [
        ["Case reference", meta["case_id"]],
        ["Report reference", reference],
        ["Report title", meta["title"]],
        ["Subject", scope],
        ["Period analysed", period],
        ["Generated", f"{generated.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC  /  {generated.astimezone(local):%Y-%m-%d %H:%M:%S} {label}"],
        ["Generated by (system user)", f"{_s(meta['generated_by'])} (authentication mode: {_s(meta['auth_mode'])})"],
        ["Display time zone", f"{_s(meta['display_timezone'])} ({label})"],
        ["Number rule", _s(meta["msisdn_rule"])],
    ]

    def compose(w: Writer) -> None:
        # ---------------------------------------------------------------- cover
        w.y = 842 - 96
        w.text_at(54, w.y, "CONFIDENTIAL - FOR OFFICIAL USE ONLY", "B", 9, (0.72, 0.15, 0.2))
        w.y -= 34
        w.text_at(54, w.y, "CALL DETAIL RECORD", "B", 24, (0.149, 0.231, 0.322))
        w.y -= 30
        w.text_at(54, w.y, "COMMUNICATION ANALYSIS REPORT", "B", 24, (0.149, 0.231, 0.322))
        w.y -= 16
        w.hline(54, 541, w.y, (0.149, 0.231, 0.322), 1.5)
        w.y -= 26
        w.paragraph(meta["title"], "B", 13, after=18)
        w.table(
            None,
            [
                ["Case reference", meta["case_id"]],
                ["Report reference", reference],
                ["Subject", scope],
                ["Period analysed", period],
                ["Records analysed", _s(totals["total_records"])],
                ["Generated (UTC)", f"{generated.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"],
                [f"Generated ({label})", f"{generated.astimezone(local):%Y-%m-%d %H:%M:%S} {label}"],
                ["Generated by (system user)", _s(meta["generated_by"])],
                ["Content digest (SHA-256 of the analysis data)", Mono(digest)],
            ],
            [30, 70],
            size=9,
            bold_first_col=True,
            shade_first_col=True,
            after=14,
        )
        w.box(
            [
                ("STATUS: UNSIGNED SYSTEM-GENERATED REPORT", "B", 10),
                (
                    "This document has NOT been certified, approved or signed. It becomes a certified document only after the responsible officer has "
                    "reviewed it and completed sections 9 (electronic-record certificate) and 10 (review and signature).",
                    "R",
                    9,
                ),
                (disclaimer, "R", 8.5),
            ]
        )
        w.new_page()

        # ---------------------------------------------------------------- contents
        w.heading_plain("CONTENTS")
        w.contents()
        w.new_page()

        # ---------------------------------------------------------------- 1 purpose and scope
        w.heading("1. Purpose and scope")
        w.paragraph(
            f"This report presents the results of a communication analysis of the call detail records (CDR) held for case {meta['case_id']} for the "
            f"period {period}. Subject: {scope}."
        )
        w.paragraph("It is intended to assist an investigation. It records separately:")
        w.bullets(
            [
                "what the stored source data shows (observed data, section 4);",
                "what the named analysis rules derive from that data (derived analysis, section 5);",
                "the limits of both (section 6);",
                "who did what in the system for this case (audit trail, section 7).",
            ]
        )
        w.paragraph("It does not identify any person and does not draw conclusions of guilt or innocence.")

        # ---------------------------------------------------------------- 2 particulars
        w.heading("2. Case and report particulars")
        w.table(None, particulars, [30, 70], size=9, bold_first_col=True, shade_first_col=True)

        # ---------------------------------------------------------------- 3 method
        w.heading("3. Method and definitions")
        w.paragraph(
            "The figures are calculated by the analysis service from the records stored for the case, within the period and for the subject named in "
            "section 2. The same rules produce the same figures for the same data."
        )
        w.table(["Term", "Meaning"], [[a, b] for a, b in DEFINITIONS], [24, 76], size=8.5, bold_first_col=True)

        # ---------------------------------------------------------------- 4 observed
        w.heading("4. Observed data")
        w.heading("4.1 Records and communication types", 2)
        w.table(
            ["Measure", "Records"],
            [
                ["Records in scope", totals["total_records"]],
                ["Calls, incoming / outgoing / direction unknown", f"{totals['incoming_calls']} / {totals['outgoing_calls']} / {totals['calls_unknown_direction']}"],
                ["SMS, incoming / outgoing / direction unknown", f"{totals['incoming_sms']} / {totals['outgoing_sms']} / {totals['sms_unknown_direction']}"],
                ["Data records", totals["data_records"]],
                ["Records not classified as call, SMS or data", totals["unclassified_records"]],
                ["First record", _when(totals["first_record_at"])],
                ["Last record", _when(totals["last_record_at"])],
            ],
            [70, 30],
            size=9,
        )
        w.heading("4.2 Call duration", 2)
        w.table(
            ["Measure", "Value"],
            [
                ["Total call duration (seconds)", dur["total_call_duration_seconds"]],
                ["Average (seconds)", _s(dur["average_call_duration_seconds"])],
                ["Median (seconds)", _s(dur["median_call_duration_seconds"])],
                ["Longest call (seconds)", _s(dur["max_call_duration_seconds"])],
                ["Calls with a duration / without", f"{dur['calls_with_duration']} / {dur['calls_missing_duration']}"],
            ],
            [70, 30],
            size=9,
        )
        w.paragraph(str(dur.get("basis", "")), "I", 8.5)
        peaks = [(p["label"], ", ".join(map(str, p["values"])), p["count"]) for k, p in fr["peaks"].items() if k != "weekday_distribution" and p]
        if peaks:
            w.heading("4.3 Peak periods", 2)
            w.table(["Period", "Value", "Records"], [list(p) for p in peaks], [50, 30, 20], size=9)
        daily = fr["daily"]
        w.heading("4.4 Records per day", 2)
        if daily:
            w.table(
                ["Date", "Total", "Incoming", "Outgoing", "Direction unknown"],
                [[d.get("period"), d.get("total"), d.get("incoming"), d.get("outgoing"), d.get("unknown_direction")] for d in daily[:DAILY_SHOWN]],
                [28, 18, 18, 18, 18],
                size=8,
            )
            if len(daily) > DAILY_SHOWN:
                w.paragraph(f"Note: {len(daily) - DAILY_SHOWN} further days are not listed here; they are in the Excel version of this report.", "I", 8.5)
        else:
            w.paragraph("No records in scope.", "I")

        cu = report.get("custody") or {}
        w.heading("4.5 Chain of custody of this case's analyses", 2)
        w.table(
            ["Measure", "Value"],
            [["Chain verified", _s(cu.get("verified"))], ["Events (searches, analyses, exports, labels)", _s(cu.get("events"))],
             ["First / last event", f"{_when(cu.get('first_event_at'))[:19]} / {_when(cu.get('last_event_at'))[:19]}"],
             ["Chain head (SHA-256)", _s(cu.get("head_hash"))]],
            [40, 60],
            size=8,
            mono=[1],
        )
        w.paragraph("Each event is hash-linked to the one before it, so a changed, removed or reordered event is detected on verification. "
                    "The state is as of the moment this report was generated.", "I", 8.5)
        records = report.get("records") or {"rows": [], "total": 0, "listed": 0}
        w.heading(f"4.6 Records with start and end time (first {RECORDS_SHOWN})", 2)
        if records["rows"]:
            w.table(
                ["Record", "From", "To", "Start (UTC)", "End (UTC)", "Duration (s)"],
                [[_s(x["record_id"])[:8], _s(x["a_party"]), _s(x["b_party"]), _stamp(x["start"]) if x["start"] else "-",
                  _stamp(x["end"]) if x["end"] else "not derivable", _s(x["duration_seconds"])] for x in records["rows"][:RECORDS_SHOWN]],
                [9, 16, 16, 21, 21, 9],
                size=7,
                mono=[0, 1, 2],
            )
            w.paragraph("End = start + duration, derived from the start time in UTC. It is 'not derivable' when the source time zone was not "
                        "confirmed at import or the record has no duration.", "I", 8.5)
            if records["total"] > min(RECORDS_SHOWN, records["listed"]):
                w.paragraph(f"Note: {records['total'] - min(RECORDS_SHOWN, records['listed'])} further records are not listed here; "
                            f"up to {records['listed']} are in the Excel version of this report.", "I", 8.5)
        else:
            w.paragraph("No records in scope.", "I")

        # ---------------------------------------------------------------- 5 derived
        w.heading("5. Derived analysis")
        w.paragraph("Everything in this section is derived by the named rules from the observed data and is an indicator for analyst review.")
        contacts = report["contacts"]["contacts"]
        w.heading(f"5.1 Most frequent contacts (first {CONTACTS_SHOWN})", 2)
        if contacts:
            w.table(
                ["#", "Contact", "Records", "Out / in", "Calls", "SMS", "Duration (s)", "First observed", "Last observed"],
                [[i, c["contact_number"], c["total_count"], f"{c['outgoing_count']} / {c['incoming_count']}", c["call_count"], c["sms_count"],
                  c["total_duration_seconds"], _when(c["first_observed"])[:16], _when(c["last_observed"])[:16]] for i, c in enumerate(contacts, start=1)],
                [4, 18, 9, 10, 7, 7, 11, 17, 17],
                size=7.5,
                mono=[1],
            )
        else:
            w.paragraph("No contacts.", "I")
        w.heading("5.2 Links of the subject", 2)
        if links:
            direct, inferred, persons = links["direct_relationships"], links["inferred_relationships"], links["persons_of_interest"]
            w.paragraph(f"Direct relationships: {len(direct)}. Inferred associations: {len(inferred)}. Analyst-labelled numbers connected within two hops: {len(persons)}.")
            if direct:
                w.table(
                    ["From", "To", "Relationship", "Depth", "Records"],
                    [[p["source"], p["target"], p["relationship_type"], p["traversal_depth"], p["strength"]] for p in direct[:LINKS_SHOWN]],
                    [28, 28, 26, 8, 10],
                    size=7.5,
                    mono=[0, 1],
                )
            if inferred:
                w.paragraph("Inferred associations (a chain of observations, not a direct relationship):", "B", 9)
                w.table(
                    ["Target", "Relationship", "Path"],
                    [[p["target"], p["relationship_type"], " > ".join(p["path"])] for p in inferred[:LINKS_SHOWN]],
                    [26, 24, 50],
                    size=7.5,
                    mono=[0, 2],
                )
            w.paragraph("Analyst-labelled numbers connected to the subject:", "B", 9)
            if persons:
                w.table(
                    ["Number", "Label", "Connection", "Depth"],
                    [[p["value"], p["analyst_label"], f"{p['observation']} - {p['relationship_type']}", p["depth"]] for p in persons],
                    [28, 20, 42, 10],
                    size=7.5,
                    mono=[0],
                )
            else:
                w.paragraph("None connected within two hops.", "I")
        else:
            w.paragraph("Not applicable: link analysis needs one subject number; this report covers the whole case.", "I")
        devices = report["devices"]["number_to_imeis"]
        w.heading(f"5.3 Device associations (first {DEVICES_SHOWN})", 2)
        if devices:
            w.table(
                ["Number", "IMEIs", "IMSIs", "IMEI values"],
                [[n["number"], n["imei_count"], n["imsi_count"], ", ".join(i["value"] for i in n["imeis"])] for n in devices[:DEVICES_SHOWN]],
                [24, 8, 8, 60],
                size=7.5,
                mono=[0, 3],
            )
            if len(devices) > DEVICES_SHOWN:
                w.paragraph(f"Note: {len(devices) - DEVICES_SHOWN} further numbers are not listed here.", "I", 8.5)
        else:
            w.paragraph("No device observations.", "I")
        findings = report["anomalies"]["findings"]
        w.heading(f"5.4 Anomaly indicators ({len(findings)})", 2)
        if findings:
            w.table(
                ["Severity", "Indicator", "Subject", "Records", "Detection reason"],
                [[a["severity"], a["title"], _s((a.get("entity") or {}).get("value")), a["supporting_record_count"], a["detection_reason"]] for a in findings[:ANOMALIES_SHOWN]],
                [10, 28, 16, 8, 38],
                size=7.5,
                mono=[2],
            )
            w.paragraph("Indicators describe patterns in the data. They do not establish identity, intent or any wrongdoing.", "I", 8.5)
        else:
            w.paragraph("No indicator met its threshold. Only the rules that ran can be said to have found nothing.", "I")
        labels = report["labels"]
        w.heading(f"5.5 Analyst labels in this case ({len(labels)})", 2)
        if labels:
            w.table(
                ["Number", "Label", "Note", "Set by", "Set at (UTC)"],
                [[x["number"], x["label"], _s(x["note"]), x["set_by"], _stamp(x["set_at"])] for x in labels],
                [20, 14, 28, 16, 22],
                size=7.5,
                mono=[0],
            )
        else:
            w.paragraph("No label has been set.", "I")

        # ---------------------------------------------------------------- 6 limitations
        w.heading("6. Limitations and warnings")
        w.bullets(LIMITATIONS, numbered=True)

        # ---------------------------------------------------------------- 7 audit trail
        w.heading("7. Audit trail")
        w.paragraph(
            f"Actions recorded in the audit store for case {meta['case_id']}, newest first, exactly as the store returned them: "
            f"{au['listed']} of {au['total']} events listed."
        )
        if au["events"]:
            w.table(
                ["#", "Time", "Action", "Actor", "Outcome", "Resource"],
                [[i, _stamp(e["occurred_at"]), e["action_type"], e["analyst_id"], e["outcome"], e["resource"]] for i, e in enumerate(au["events"], start=1)],
                [5, 22, 24, 13, 10, 26],
                size=7,
                mono=[5],
            )
        else:
            w.paragraph("No events listed.", "I")
        if au["total"] > au["listed"]:
            w.paragraph(f"Note: {au['total'] - au['listed']} older audit events are not listed.", "I", 8.5)

        # ---------------------------------------------------------------- 8 integrity
        w.ensure(210)
        w.heading("8. Report integrity and verification")
        w.table(
            None,
            [
                ["Report reference", reference],
                ["Content digest (SHA-256 of the analysis data)", Mono(digest)],
                ["SHA-256 of this PDF file", "Recorded by the system in the audit store when the report is generated (audit action report.export, parameter sha256). A file cannot contain its own hash, so it is not printed here."],
            ],
            [34, 66],
            bold_first_col=True,
            shade_first_col=True,
        )
        w.paragraph(integrity, "I", 8.5)
        w.paragraph("To verify a copy of this report:")
        w.bullets(
            [
                "Calculate its SHA-256 (Windows: certutil -hashfile <file> SHA256; Linux or macOS: sha256sum <file>).",
                "Compare the result with the sha256 recorded in the audit event report.export for this case. They must be identical.",
                "A difference means the copy is not the file the system produced, and it should not be relied upon.",
            ],
            numbered=True,
        )

        # ---------------------------------------------------------------- 9 certificate
        w.new_page()
        w.heading("9. Certificate for an electronic record (template)")
        w.paragraph(
            "TEMPLATE ONLY - NOT COMPLETED AND NOT SIGNED. This system cannot sign or certify. The text below follows the usual structure of the "
            "certificate required for electronic records under Section 63(4) of the Bharatiya Sakshya Adhiniyam, 2023 (earlier Section 65B(4) of the "
            "Indian Evidence Act, 1872). The exact wording and the prescribed form must be confirmed with the responsible legal authority before use.",
            "I",
            8.5,
        )
        w.heading("Part A - to be completed by the person in charge of the computer or communication device", 2)
        w.paragraph(
            "I, ______________________________ (name), ______________________________ (designation), of ______________________________ "
            "(office / organisation), state as follows:"
        )
        w.bullets(
            [
                f"I produced / caused to be produced the electronic record described below, which is the report with reference {reference}, case "
                f"{meta['case_id']}, generated by the CDR Analysis system.",
                "The record was produced by a computer / system that was used regularly to create, store and process information for the purposes of the "
                "investigation, in the ordinary course of those activities, and the information it contains was regularly fed into it in that course.",
                "Throughout the relevant period the computer / system was operating properly; or, if it was not, the respects in which it was not did not "
                "affect the record or the accuracy of its contents.",
                "The information in the record is a reproduction of, or is derived from, information fed into the computer / system in the ordinary course.",
                "Hash of the electronic record (SHA-256): ________________________________________________________________ "
                "(copy it from the audit event report.export at the time of signing).",
            ],
            numbered=True,
        )
        w.table(None, [["Name", ""], ["Designation", ""], ["Place and date", ""], ["Signature and seal", ""]], [30, 70], bold_first_col=True, shade_first_col=True, min_row_height=26)
        w.heading("Part B - to be completed by the expert (where required)", 2)
        w.paragraph(
            "I, ______________________________ (name), ______________________________ (designation / qualification), have examined the electronic "
            "record described in Part A and the system that produced it, and certify that the statements in Part A are, to the best of my knowledge "
            "and belief, correct. Hash of the electronic record (SHA-256): ________________________________________________________________"
        )
        w.table(None, [["Name", ""], ["Designation", ""], ["Place and date", ""], ["Signature and seal", ""]], [30, 70], bold_first_col=True, shade_first_col=True, min_row_height=26)

        # ---------------------------------------------------------------- 10 review
        w.new_page()
        w.heading("10. Review and signature")
        w.paragraph("This report is UNSIGNED. The roles below are completed by hand. No approval step exists in the system.")
        w.table(
            ["Role", "Name", "Designation", "Date", "Signature and seal"],
            [
                ["Prepared by (system user)", _s(meta["generated_by"]), "", f"{generated.astimezone(local):%Y-%m-%d}", ""],
                ["Reviewed by", "", "", "", ""],
                ["Approved by", "", "", "", ""],
            ],
            [22, 20, 18, 14, 26],
            bold_first_col=True,
            min_row_height=34,
        )
        w.paragraph("Distribution: ____________________________________________________      Copy no.: ______", after=4)

    return build_pdf(pdf_meta, compose)
