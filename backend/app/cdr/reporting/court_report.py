# ruff: noqa: E501  (report prose and layout constants; same exemption as renderers.py)
"""Court-format layout of the D3 location investigation report (PDF).

Structure (numbered, with contents page and bookmarks): cover, 1 purpose and scope, 2 particulars, 3 source files and hashes,
4 method and definitions, 5 observed source data, 6 derived analysis, 7 limitations and warnings, 8 audit trail, 9 chain of custody,
10 report integrity and verification, 11 electronic-record certificate (template), 12 review and signature.

What this module does NOT do: certify, sign or approve anything. The report is always marked UNSIGNED. Sections 11 and 12 are
blank forms for the responsible officer; the SHA-256 of the finished file cannot be printed inside the file itself, so section 10
says where it is recorded (custody event ``report.created``) and how to check a copy. Nothing is reconstructed: audit and custody
events are listed exactly as the stores returned them, and a missing permission or a cut page is stated.
"""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from app.cdr.reporting.court_pdf import Mono, PdfMeta, Writer, build_pdf

IST = ZoneInfo("Asia/Kolkata")
SITE_RECORDS_SHOWN = 3
COLOCATION_SHOWN = 20
COMMON_SHOWN = 10

DEFINITIONS = [
    (
        "Call detail record (CDR)",
        "A record kept by a telecom operator for one communication event (call, SMS or data session): who, when, how long, "
        "which network cell served it.",
    ),
    (
        "Serving tower / site",
        "The network cell recorded for the event. A site is the position of that cell in the tower register. It is an approximate "
        "reference point and is NOT the position of the device or of the person.",
    ),
    (
        "Located / unlocated",
        "An event is located only when its cell could be matched to a tower with coordinates in the tower register. An event that "
        "cannot be matched is listed as unlocated and is never drawn or guessed.",
    ),
    ("Observed", "Facts counted directly from the stored source records (section 5)."),
    (
        "Derived",
        "Results produced by the named analysis rules from the observed data (section 6). They are investigative indicators that need analyst "
        "review. They are not conclusions and carry no score, severity or confidence value.",
    ),
    (
        "Masked identifiers",
        "Phone numbers and device identifiers are shown masked. The full values are held in the case records.",
    ),
    (
        "Times",
        "Timestamps are shown as stored, with their UTC offset. The generation time is also shown in Indian Standard Time (IST, UTC+05:30).",
    ),
]


def _s(value: object) -> str:
    return "-" if value is None or value == "" else str(value)


def _when(value: object) -> str:
    return _s(value).replace("T", " ")


def _instant(iso: str) -> datetime:
    parsed = datetime.fromisoformat(iso)
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def content_digest(meta: dict, summary: dict) -> str:
    """SHA-256 of the canonical analysis data (not of the PDF file): lets a reader check the figures independently of the layout."""
    basis = {
        "case_id": meta["case_id"],
        "period_from": meta["period_from"],
        "period_to": meta["period_to"],
        "identifiers": meta["identifiers"],
        "rule_version": meta["rule_version"],
        "summary": summary,
    }
    return hashlib.sha256(
        json.dumps(basis, sort_keys=True, default=str, separators=(",", ":")).encode()
    ).hexdigest()


def report_reference(meta: dict) -> str:
    when = _instant(meta["generated_at"]).astimezone(UTC)
    return f"D3-{meta['case_id']}-{when:%Y%m%dT%H%M%SZ}"


HASH_KEYS = ("content_sha256", "sha256", "sha256_observed")


def _hash_of(event: dict) -> str | None:
    details = event.get("details") or {}
    for key in HASH_KEYS:
        if details.get(key):
            return str(details[key])
    return None


def _stamp(value: object) -> str:
    """Event time to the second, in UTC."""
    try:
        return f"{_instant(str(value)).astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"
    except ValueError:
        return _when(value)


def _source_file_rows(events: list[dict]) -> list[list[object]]:
    """One row per (target, hash): the first event that carried it. Repeated confirmations of the same file are not repeated."""
    seen: set[tuple[str, str]] = set()
    rows: list[list[object]] = []
    for e in events:
        digest = _hash_of(e)
        target = e.get("target") or {}
        key = (str(target.get("id")), digest or "")
        if not digest or key in seen:
            continue
        seen.add(key)
        rows.append(
            [
                len(rows) + 1,
                _stamp(e.get("occurred_at")),
                _s(e.get("event_type")),
                f"{_s(target.get('type'))} {_s(target.get('id'))}",
                Mono(digest),
            ]
        )
    return rows


def _event_rows(events: list[dict]) -> list[list[object]]:
    rows: list[list[object]] = []
    for number, e in enumerate(events, start=1):
        target = e.get("target") or {}
        rows.append(
            [
                number,
                _stamp(e.get("occurred_at")),
                _s(e.get("event_type")),
                _s(e.get("actor")),
                Mono(f"{_s(target.get('type'))} {_s(target.get('id'))}"),
                _s(e.get("outcome")),
            ]
        )
    return rows


def court_pdf(meta: dict, summary: dict, trail: dict | None, disclaimer: str) -> bytes:
    trail = trail or {}
    generated = _instant(meta["generated_at"])
    reference = report_reference(meta)
    digest = content_digest(meta, summary)
    obs = summary["observed"]
    derived = summary["derived"]
    identifiers = ", ".join(meta["identifiers"]) or "none (all records of the case)"
    pdf_meta = PdfMeta(
        title=f"{meta['title']} - {reference}",
        author=str(meta["generated_by"]),
        subject=f"CDR analysis report, case {meta['case_id']}",
        keywords="CDR, call detail records, location, tower, case " + str(meta["case_id"]),
        created=generated,
        header_left="CONFIDENTIAL - FOR OFFICIAL USE",
        header_right=f"Case {meta['case_id']}   |   Ref {reference}",
        footer_left="Unsigned system-generated report. Not certified until reviewed and signed (sections 11 and 12).",
    )
    source_files = _source_file_rows(trail.get("custody", []))

    def compose(w: Writer) -> None:
        # ---------------------------------------------------------------- cover
        w.y = 842 - 96
        w.text_at(54, w.y, "CONFIDENTIAL - FOR OFFICIAL USE ONLY", "B", 9, (0.72, 0.15, 0.2))
        w.y -= 34
        w.text_at(54, w.y, "CALL DETAIL RECORD", "B", 24, (0.149, 0.231, 0.322))
        w.y -= 30
        w.text_at(54, w.y, "ANALYSIS REPORT", "B", 24, (0.149, 0.231, 0.322))
        w.y -= 16
        w.hline(54, 541, w.y, (0.149, 0.231, 0.322), 1.5)
        w.y -= 26
        w.paragraph(meta["title"], "B", 13, after=18)
        w.table(
            None,
            [
                ["Case reference", meta["case_id"]],
                ["Report reference", reference],
                [
                    "Period analysed",
                    f"{_when(meta['period_from'])}  to  {_when(meta['period_to'])}",
                ],
                ["Identifiers analysed (masked)", identifiers],
                ["Records considered", _s(obs.get("records"))],
                ["Generated (UTC)", f"{generated.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC"],
                ["Generated (IST)", f"{generated.astimezone(IST):%Y-%m-%d %H:%M:%S} IST"],
                ["Generated by (system user)", _s(meta["generated_by"])],
                ["Analysis rule set", _s(meta["rule_version"])],
                ["Report software", _s(meta["renderer"])],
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
                    "reviewed it and completed sections 11 (electronic-record certificate) and 12 (review and signature).",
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
            f"This report presents the results of an analysis of call detail records (CDR) held for case {meta['case_id']} for the period "
            f"{_when(meta['period_from'])} to {_when(meta['period_to'])}. Identifiers analysed: {identifiers}."
        )
        w.paragraph("It is intended to assist an investigation. It records separately:")
        w.bullets(
            [
                "what the stored source data shows (observed data, section 5);",
                "what the named analysis rules derive from that data (derived analysis, section 6);",
                "the limits of both (section 7);",
                "who did what and which files were handled (audit trail and chain of custody, sections 8 and 9).",
            ]
        )
        w.paragraph(
            "It does not identify any person, does not establish where a subscriber was, and does not draw conclusions of guilt or innocence."
        )

        # ---------------------------------------------------------------- 2 particulars
        w.heading("2. Case and report particulars")
        w.table(
            None,
            [
                ["Case reference", meta["case_id"]],
                ["Report reference", reference],
                ["Report title", meta["title"]],
                [
                    "Period analysed",
                    f"{_when(meta['period_from'])}  to  {_when(meta['period_to'])}",
                ],
                ["Identifiers (masked)", identifiers],
                [
                    "Generated",
                    f"{generated.astimezone(UTC):%Y-%m-%d %H:%M:%S} UTC  /  {generated.astimezone(IST):%Y-%m-%d %H:%M:%S} IST",
                ],
                ["Generated by", _s(meta["generated_by"])],
                ["Analysis rule set", _s(meta["rule_version"])],
            ],
            [30, 70],
            size=9,
            bold_first_col=True,
            shade_first_col=True,
        )

        # ---------------------------------------------------------------- 3 source files
        w.heading("3. Source files and recorded hashes")
        w.paragraph(
            "Files handled for this case, as recorded in the custody store, with the SHA-256 hash recorded for each. A hash identifies the exact "
            "content of a file: a copy with a different hash is a different file."
        )
        if source_files:
            w.table(
                ["#", "First recorded", "Event", "Target", "SHA-256"],
                source_files,
                [5, 17, 19, 24, 35],
                size=7.5,
                mono=[3, 4],
            )
            if any("X" in str(row[4]) for row in source_files):
                w.paragraph(
                    "Some hash values contain X characters: the system's safety filter masks long digit runs in values it returns, so those hashes "
                    "are partly masked here. The complete values are held in the custody store.",
                    "I",
                    8.5,
                )
        else:
            w.paragraph(
                "No file hash was returned by the custody store for this report (see section 9 for the reason, where one is recorded).",
                "I",
            )

        # ---------------------------------------------------------------- 4 method
        w.heading("4. Method and definitions")
        w.paragraph(
            f"Analysis rule set: {_s(meta['rule_version'])}. Each derived result in section 6 names the rule and its version."
        )
        w.table(
            ["Term", "Meaning in this report"],
            [[t, d] for t, d in DEFINITIONS],
            [24, 76],
            bold_first_col=True,
        )

        # ---------------------------------------------------------------- 5 observed
        w.heading("5. Observed source data")
        w.table(
            ["Measure", "Value"],
            [
                ["Records considered", _s(obs.get("records"))],
                ["Serving-tower sites seen", _s(obs.get("towers_seen"))],
                ["First event", _when(obs.get("first_event"))],
                ["Last event", _when(obs.get("last_event"))],
            ],
            [40, 60],
            bold_first_col=True,
        )
        for title, key in (
            ("5.1 Records by event type", "by_event_type"),
            ("5.2 Records by location status", "location_status"),
        ):
            w.heading(title, 2)
            items = sorted((obs.get(key) or {}).items(), key=lambda kv: str(kv[0]))
            if items:
                w.table(["Value", "Records"], [[k, v] for k, v in items], [60, 40])
            else:
                w.paragraph("No records.", "I")

        # ---------------------------------------------------------------- 6 derived
        w.heading("6. Derived analysis")
        w.paragraph(
            "Indicators for analyst review, not conclusions. Record references point to the source records of the case.",
            "I",
        )
        w.heading("6.1 Activity per identifier", 2)
        per_entity = derived.get("per_entity") or []
        if per_entity:
            w.table(
                ["Identifier", "Records", "Located", "First located event", "Last located event"],
                [
                    [
                        e["entity_index"] + 1,
                        e["records"],
                        e["located_for_entity"],
                        _when(e["first_located"]),
                        _when(e["last_located"]),
                    ]
                    for e in per_entity
                ],
                [12, 12, 12, 32, 32],
            )
            w.heading("6.2 Most frequent serving-tower sites", 2)
            rows = []
            for e in per_entity:
                for s in e["top_sites"]:
                    ids = s["record_ids"]
                    shown = ", ".join(ids[:SITE_RECORDS_SHOWN]) + (
                        f" (+{len(ids) - SITE_RECORDS_SHOWN} more)"
                        if len(ids) > SITE_RECORDS_SHOWN
                        else ""
                    )
                    rows.append(
                        [
                            e["entity_index"] + 1,
                            _s(s["site_name"]),
                            _s(s["site_key"]),
                            s["event_count"],
                            shown,
                        ]
                    )
            if rows:
                w.table(
                    ["Id.", "Site", "Site key", "Events", "Source records"],
                    rows,
                    [6, 20, 24, 8, 42],
                    mono=[4],
                )
            else:
                w.paragraph("No located sites.", "I")
        else:
            w.paragraph("No per-identifier activity.", "I")
        w.heading("6.3 Common sites", 2)
        common = derived.get("common_towers")
        if isinstance(common, list):
            if common:
                w.table(
                    ["Site key", "Site", "Identifiers"],
                    [
                        [c["key"], _s(c["site"]["site_name"]), c["entity_count"]]
                        for c in common[:COMMON_SHOWN]
                    ],
                    [45, 40, 15],
                )
                if len(common) > COMMON_SHOWN:
                    w.paragraph(
                        f"{len(common) - COMMON_SHOWN} more common sites are not listed.", "I"
                    )
            else:
                w.paragraph("No site is shared by the identifiers analysed.", "I")
        else:
            w.paragraph("Not applicable: common-site analysis needs at least two identifiers.", "I")
        w.heading("6.4 Co-location occasions", 2)
        colo = derived.get("co_location")
        if isinstance(colo, list):
            if colo:
                w.table(
                    ["Time (identifier 1)", "Time (identifier 2)", "Site", "Records"],
                    [
                        [
                            _when(o["a"]["time"]),
                            _when(o["b"]["time"]),
                            _s(o["site"]["site_name"]),
                            f"{o['a']['record_id']}, {o['b']['record_id']}",
                        ]
                        for o in colo[:COLOCATION_SHOWN]
                    ],
                    [24, 24, 22, 30],
                    mono=[3],
                )
                w.paragraph(
                    f"{min(len(colo), COLOCATION_SHOWN)} of {len(colo)} occasions listed."
                    if len(colo) > COLOCATION_SHOWN
                    else f"{len(colo)} occasions listed.",
                    "I",
                )
            else:
                w.paragraph(
                    "No co-location occasion was found for the period and window used.", "I"
                )
        else:
            w.paragraph("Not applicable: co-location needs at least two identifiers.", "I")
        w.heading("6.5 Data-quality findings", 2)
        findings = derived.get("anomalies") or []
        if findings:
            w.table(
                ["Rule", "Version", "Finding", "Count"],
                [[f["rule_id"], f["rule_version"], f["description"], f["count"]] for f in findings],
                [12, 17, 55, 16],
            )
        else:
            w.paragraph("No data-quality finding was raised.", "I")

        # ---------------------------------------------------------------- 7 limitations
        w.heading("7. Limitations and warnings")
        w.heading("7.1 System warnings", 2)
        w.bullets(list(summary.get("system_warnings") or []) or ["None."], numbered=True)
        w.heading("7.2 Data limitations", 2)
        w.bullets(list(summary.get("data_limitations") or []) or ["None."], numbered=True)

        # ---------------------------------------------------------------- 8 audit trail
        w.heading("8. Audit trail")
        w.paragraph(
            "Events recorded in the audit store for this case, as returned by the store. None is reconstructed."
        )
        audit = trail.get("audit") or []
        if audit:
            w.table(
                ["#", "Time", "Event", "Actor", "Target", "Outcome"],
                _event_rows(audit),
                [6, 21, 25, 14, 23, 11],
                size=7.5,
                mono=[4],
            )
        else:
            w.paragraph("No events listed.", "I")
        if trail.get("audit_note"):
            w.paragraph("Note: " + str(trail["audit_note"]), "I")

        # ---------------------------------------------------------------- 9 custody
        w.heading("9. Chain of custody")
        w.paragraph(
            "Events recorded in the custody store for the evidence and reports of this case. None is reconstructed."
        )
        custody = trail.get("custody") or []
        if custody:
            w.table(
                ["#", "Time", "Event", "Actor", "Target", "Outcome"],
                _event_rows(custody),
                [6, 21, 25, 14, 23, 11],
                size=7.5,
                mono=[4],
            )
        else:
            w.paragraph("No events listed.", "I")
        if trail.get("custody_note"):
            w.paragraph("Note: " + str(trail["custody_note"]), "I")

        # ---------------------------------------------------------------- 10 integrity
        w.ensure(210)  # keep the heading, the table and the three verification steps on one page
        w.heading("10. Report integrity and verification")
        w.table(
            None,
            [
                ["Report reference", reference],
                ["Content digest (SHA-256 of the analysis data)", Mono(digest)],
                [
                    "SHA-256 of this PDF file",
                    "Recorded by the system in the custody store when the report was created (event report.created), and shown on the "
                    "Reports page for this case. A file cannot contain its own hash, so it is not printed here.",
                ],
            ],
            [34, 66],
            bold_first_col=True,
            shade_first_col=True,
        )
        w.paragraph("To verify a copy of this report:")
        w.bullets(
            [
                "Calculate its SHA-256 (Windows: certutil -hashfile <file> SHA256; Linux or macOS: sha256sum <file>).",
                "Compare the result with the hash recorded for this report reference. They must be identical.",
                "A difference means the copy is not the file the system produced, and it should not be relied upon.",
            ],
            numbered=True,
        )

        # ---------------------------------------------------------------- 11 certificate
        w.new_page()
        w.heading("11. Certificate for an electronic record (template)")
        w.paragraph(
            "TEMPLATE ONLY - NOT COMPLETED AND NOT SIGNED. This system cannot sign or certify. The text below follows the usual structure of the "
            "certificate required for electronic records under Section 63(4) of the Bharatiya Sakshya Adhiniyam, 2023 (earlier Section 65B(4) of "
            "the Indian Evidence Act, 1872). The exact wording and the prescribed form must be confirmed with the responsible legal authority "
            "before use.",
            "I",
            8.5,
        )
        w.heading(
            "Part A - to be completed by the person in charge of the computer or communication device",
            2,
        )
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
                "(copy it from the custody event report.created or the Reports page at the time of signing).",
            ],
            numbered=True,
        )
        w.table(
            None,
            [["Name", ""], ["Designation", ""], ["Place and date", ""], ["Signature and seal", ""]],
            [30, 70],
            bold_first_col=True,
            shade_first_col=True,
            min_row_height=26,
        )
        w.heading("Part B - to be completed by the expert (where required)", 2)
        w.paragraph(
            "I, ______________________________ (name), ______________________________ (designation / qualification), have examined the "
            "electronic record described in Part A and the system that produced it, and certify that the statements in Part A are, to the best of "
            "my knowledge and belief, correct. Hash of the electronic record (SHA-256): "
            "________________________________________________________________"
        )
        w.table(
            None,
            [["Name", ""], ["Designation", ""], ["Place and date", ""], ["Signature and seal", ""]],
            [30, 70],
            bold_first_col=True,
            shade_first_col=True,
            min_row_height=26,
        )

        # ---------------------------------------------------------------- 12 review
        w.new_page()
        w.heading("12. Review and signature")
        w.paragraph(
            "This report is UNSIGNED. The roles below are completed by hand. No approval step exists in the system."
        )
        w.table(
            ["Role", "Name", "Designation", "Date", "Signature and seal"],
            [
                [
                    "Prepared by (system user)",
                    _s(meta["generated_by"]),
                    "",
                    f"{generated.astimezone(IST):%Y-%m-%d}",
                    "",
                ],
                ["Reviewed by", "", "", "", ""],
                ["Approved by", "", "", "", ""],
            ],
            [22, 20, 18, 14, 26],
            bold_first_col=True,
            min_row_height=34,
        )
        w.paragraph(
            "Distribution: ____________________________________________________      Copy no.: ______",
            after=4,
        )

    return build_pdf(pdf_meta, compose)


def cover_rows(meta: dict, summary: dict, disclaimer: str) -> list[list[object]]:
    """Cover sheet of the Excel edition: the same particulars, digest and status statement as the PDF cover."""
    return [
        ["Field", "Value"],
        ["Document", "CALL DETAIL RECORD ANALYSIS REPORT (spreadsheet edition)"],
        ["Classification", "CONFIDENTIAL - FOR OFFICIAL USE"],
        ["Case reference", meta["case_id"]],
        ["Report reference", report_reference(meta)],
        ["Report title", meta["title"]],
        ["Period analysed", f"{meta['period_from']}  to  {meta['period_to']}"],
        [
            "Identifiers analysed (masked)",
            ", ".join(meta["identifiers"]) or "none (all records of the case)",
        ],
        ["Records considered", summary["observed"].get("records")],
        ["Generated (UTC)", meta["generated_at"]],
        ["Generated by (system user)", meta["generated_by"]],
        ["Analysis rule set", meta["rule_version"]],
        ["Content digest (SHA-256 of the analysis data)", content_digest(meta, summary)],
        [
            "Status",
            "UNSIGNED SYSTEM-GENERATED REPORT. Not certified, approved or signed. The PDF edition carries the "
            "electronic-record certificate template and the signature block.",
        ],
        ["Reliability statement", disclaimer],
        [
            "File integrity",
            "The SHA-256 of this file is recorded in the custody store when the report is created (event "
            "report.created) and shown on the Reports page. A file cannot contain its own hash.",
        ],
    ]
