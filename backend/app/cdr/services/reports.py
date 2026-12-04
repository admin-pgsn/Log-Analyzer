"""D3-10 reports (development): build from the D3-09 summary, render PDF/XLSX, store encrypted.

* Created with ``cdr.d3.report.create`` on the case; the content is the investigation summary
  (observed / derived / system warnings kept separate) with source record references.
* Stored through the existing ``FileStore`` (``purpose=report``, case-bound): staged -> final,
  custody events ``file.staged`` / ``file.finalized``; audit event ``report.created``.
* Read through Step 7 ``verified_release`` (``evidence.accessed``) and exported only through
  ``authorized_export`` (``report.exported``, justification, export route).
* Identifiers in reports are always MASKED (unmasked reports are not implemented).
* Every report carries the AUDIT TRAIL and the CHAIN OF CUSTODY of the case (events recorded in the audit and custody
  stores, none reconstructed; if the caller may not read them, or a page was cut, the report says so).
* Not an official or certified forensic report: no approval or signature process exists
  (DR-15 signing PROPOSED). Every report states this.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, select, tuple_

from app.cdr.models.file_object import FileObject, FilePurpose, FileStatus
from app.cdr.outbox.custody_extension import append_custody_event
from app.cdr.reporting.court_report import cover_rows, court_pdf, report_reference
from app.cdr.reporting.styled_renderers import render_xlsx
from app.cdr.security.context import SecurityContext
from app.cdr.security.masking import mask_identifier
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.analysis import AnalysisService
from app.cdr.services.errors import ServiceDenied, ServiceRefused
from app.cdr.services.events import EventViewService
from app.cdr.services.locations import RULE_VERSION, Entity
from app.core.report_names import report_file_name

DISCLAIMER = (
    "DEVELOPMENT REPORT - generated from SYNTHETIC/development data sources. Not an official or "
    "certified forensic report: no approval or signature process exists (DR-15). Tower-based "
    "locations are approximate serving-tower sites, not device positions. Derived results are "
    "indicators for analyst review, not conclusions."
)
MEDIA_TYPES = {
    "pdf": "application/pdf",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


TRAIL_LIMIT = 200  # events of each kind listed in a report


class ReportEvent(StrEnum):
    CREATED = "report.created"  # custody event (Phase 1 custody writer, P1-B9 Option A)


class ReportService:
    def __init__(self, runtime) -> None:
        self._runtime = runtime
        self._store = runtime.store
        self._sessions = runtime.sessions

    def create(
        self,
        ctx: SecurityContext,
        case_id: str,
        *,
        fmt: str,
        entities: list[Entity],
        time_from: datetime,
        time_to: datetime,
        window_seconds: int | None,
        title: str | None,
    ) -> dict:
        if not ctx.allowed(ProtectedOperation.REPORT_CREATE, case_id):
            raise ServiceDenied("report.create")
        if fmt not in MEDIA_TYPES:
            raise ServiceRefused("format_invalid")
        summary = AnalysisService(self._runtime).summary(
            ctx,
            case_id,
            entities,
            time_from,
            time_to,
            window_seconds=window_seconds,
            operation=ProtectedOperation.REPORT_CREATE,
        )
        trail = self._trail(ctx, case_id)
        generated = datetime.now(UTC)
        meta = {
            "title": (title or "D3 location investigation report")[:200],
            "case_id": case_id,
            "generated_at": generated.isoformat(),
            "generated_by": ctx.principal.subject_id,
            "period_from": time_from.isoformat(),
            "period_to": time_to.isoformat(),
            "identifiers": [f"{e.kind} {mask_identifier(e.value)}" for e in entities],
            "rule_version": RULE_VERSION,
            "renderer": "d3-court-renderer-v1 (DR-04 PENDING: ASCII/Latin text only)",
        }
        content = _xlsx(meta, summary, trail) if fmt == "xlsx" else _pdf(meta, summary, trail)
        actor = ctx.principal.subject_id
        staged = self._store.stage(
            [content],
            purpose=FilePurpose.REPORT,
            created_by=actor,
            case_id=case_id,
            original_file_name=f"D3-report.{fmt}",
            declared_media_type=MEDIA_TYPES[fmt],
        )
        final = self._store.finalize(staged.file_id, actor=actor)
        with self._sessions.begin() as session:
            append_custody_event(
                session,
                event_type=ReportEvent.CREATED,
                aggregate_key=f"file:{final.file_id}",
                actor=actor,
                target_type="report",
                target_id=str(final.file_id),
                case_id=case_id,
                details={
                    "format": fmt,
                    "content_sha256": final.content_sha256,
                    "size_bytes": final.size_bytes,
                    "entity_count": len(entities),
                    "period_from": time_from.isoformat(),
                    "period_to": time_to.isoformat(),
                    "window_seconds": window_seconds,
                    "rule_version": RULE_VERSION,
                },
            )
        return _report_dict(self._row(final.file_id))

    def _trail(self, ctx: SecurityContext, case_id: str) -> dict:
        """Audit events and custody events of the case for the report. Nothing is reconstructed; what could not be
        read, or was cut at the page limit, is stated."""
        out: dict = {"audit": [], "audit_note": None, "custody": [], "custody_note": None}
        view = EventViewService(self._runtime)
        if ctx.allowed(ProtectedOperation.AUDIT_READ, case_id):
            try:
                items, cursor = view.audit(ctx, case_id, time_from=None, time_to=None, event_type=None, target_type=None,
                                           target_id=None, limit=TRAIL_LIMIT, cursor=None)
                out["audit"] = items
                if cursor:
                    out["audit_note"] = f"Only the first {TRAIL_LIMIT} audit events are listed; more exist in the audit store."
            except Exception:  # noqa: BLE001 - never fail the report; say what is missing
                out["audit_note"] = "The audit trail could not be read when this report was created."
        else:
            out["audit_note"] = "Not included: the report creator may not read the audit trail of this case."
        if ctx.allowed(ProtectedOperation.CUSTODY_READ, case_id):
            try:
                items, cursor, completeness = view.custody(ctx, case_id, evidence_ref=None, time_from=None, time_to=None,
                                                          event_type=None, limit=TRAIL_LIMIT, cursor=None)
                out["custody"] = items
                notes = [completeness.get("notice")] if completeness.get("notice") else []
                if cursor:
                    notes.append(f"Only the first {TRAIL_LIMIT} custody events are listed; more exist in the custody store.")
                out["custody_note"] = " ".join(notes) or None
            except Exception:  # noqa: BLE001
                out["custody_note"] = "The chain of custody could not be read when this report was created."
        else:
            out["custody_note"] = "Not included: the report creator may not read the chain of custody of this case."
        return out

    def _row(self, file_id: uuid.UUID) -> FileObject:
        with self._sessions() as session:
            row = session.get(FileObject, file_id)
            session.expunge(row)
            return row

    def list(self, ctx: SecurityContext, case_id: str) -> list[dict]:
        if not ctx.allowed(ProtectedOperation.REPORT_READ, case_id):
            raise ServiceDenied("report.read")
        with self._sessions() as session:
            rows = session.scalars(
                select(FileObject)
                .where(
                    FileObject.purpose == FilePurpose.REPORT.value,
                    FileObject.case_id == case_id,
                    FileObject.status == FileStatus.FINAL.value,
                )
                .order_by(FileObject.created_at.desc(), FileObject.file_id)
            ).all()
            return [_report_dict(r) for r in rows]

    def download_name(self, row: FileObject) -> str:
        """``<case>-CDRL-<n>-v1.<pdf|xlsx>``: n counts the case's location reports in the order they were made."""
        fmt = "pdf" if (row.declared_media_type or "").endswith("pdf") else "xlsx"
        with self._sessions() as session:
            number = session.scalar(
                select(func.count()).select_from(FileObject).where(
                    FileObject.purpose == FilePurpose.REPORT.value,
                    FileObject.case_id == row.case_id,
                    FileObject.status == FileStatus.FINAL.value,
                    tuple_(FileObject.created_at, FileObject.file_id) <= (row.created_at, row.file_id),
                )
            )
        return report_file_name(row.case_id, "CDRL", int(number or 1), ext=fmt)

    def report_of_case(self, case_id: str, file_id: uuid.UUID) -> FileObject:
        """The report row if it belongs to ``case_id`` (otherwise 'not found')."""
        with self._sessions() as session:
            row = session.get(FileObject, file_id)
            if (
                row is None
                or row.purpose != FilePurpose.REPORT.value
                or row.case_id != case_id
                or row.status != FileStatus.FINAL.value
            ):
                raise ServiceRefused("report_not_found")
            session.expunge(row)
            return row


def _report_dict(row: FileObject) -> dict:
    fmt = "pdf" if (row.declared_media_type or "").endswith("pdf") else "xlsx"
    return {
        "report_id": str(row.file_id),
        "case_id": row.case_id,
        "format": fmt,
        "status": row.status,
        "created_by": row.created_by,
        "created_at": row.created_at.isoformat(),
        "content_sha256": row.content_sha256,
        "size_bytes": row.size_bytes,
        "certified": False,
        "disclaimer": DISCLAIMER,
    }


def _lines(meta: dict, summary: dict, trail: dict | None = None) -> list[str]:
    obs = summary["observed"]
    out = [
        DISCLAIMER,
        "",
        f"Case: {meta['case_id']}   Period: {meta['period_from']} - {meta['period_to']}",
        f"Generated: {meta['generated_at']} by {meta['generated_by']}",
        f"Rules: {meta['rule_version']}",
        f"Identifiers (masked): {', '.join(meta['identifiers'])}",
        "",
        "OBSERVED SOURCE DATA",
        f"  Records: {obs['records']}   Towers seen: {obs['towers_seen']}",
        f"  By event type: {obs['by_event_type']}",
        f"  Location status: {obs['location_status']}",
        f"  First event: {obs['first_event']}   Last event: {obs['last_event']}",
        "",
        "DERIVED ANALYSIS (indicators for analyst review, not conclusions)",
    ]
    for entity in summary["derived"]["per_entity"]:
        out.append(
            f"  Identifier {entity['entity_index'] + 1}: {entity['records']} records, "
            f"{entity['located_for_entity']} located; first {entity['first_located']}, "
            f"last {entity['last_located']}"
        )
        for site in entity["top_sites"]:
            out.append(
                f"    Site {site['site_name']} ({site['site_key']}): {site['event_count']} events; "
                f"records {', '.join(site['record_ids'][:5])}"
            )
    common = summary["derived"].get("common_towers")
    if isinstance(common, list):
        out.append(f"  Common sites: {len(common)}")
        for item in common[:10]:
            out.append(
                f"    {item['key']} ({item['site']['site_name']}): "
                f"{item['entity_count']} identifiers"
            )
    colo = summary["derived"].get("co_location")
    if isinstance(colo, list):
        out.append(f"  Co-location occasions (first 20): {len(colo)}")
        for item in colo[:20]:
            out.append(
                f"    {item['a']['time']} / {item['b']['time']} at {item['site']['site_name']}: "
                f"records {item['a']['record_id']}, {item['b']['record_id']}"
            )
    for finding in summary["derived"].get("anomalies") or []:
        out.append(
            f"  Data quality {finding['rule_id']} v{finding['rule_version']}: "
            f"{finding['description']} "
            f"({finding['count']})"
        )
    out += ["", "SYSTEM WARNINGS"] + [f"  - {w}" for w in summary["system_warnings"]]
    out += ["", "DATA LIMITATIONS"] + [f"  - {w}" for w in summary["data_limitations"]]
    out += _trail_lines(trail)
    out += ["", "ANALYST NOTES: not available (BLOCKED - needs storage approval)."]
    return out


def _short(event: dict) -> str:
    target = event.get("target") or {}
    outcome = f" [{event['outcome']}]" if event.get("outcome") else ""
    return f"{event['occurred_at']}  {event['event_type']}  by {event.get('actor')}  on {target.get('type')} {target.get('id')}{outcome}"


def _trail_lines(trail: dict | None) -> list[str]:
    """AUDIT TRAIL and CHAIN OF CUSTODY sections (events as recorded; none reconstructed)."""
    trail = trail or {}
    out = ["", "AUDIT TRAIL (events recorded for this case, newest first as returned by the audit store)"]
    out += [f"  {_short(e)}" for e in trail.get("audit", [])] or ["  (no events listed)"]
    if trail.get("audit_note"):
        out.append(f"  NOTE: {trail['audit_note']}")
    out += ["", "CHAIN OF CUSTODY (events recorded for the evidence and reports of this case)"]
    out += [f"  {_short(e)}" for e in trail.get("custody", [])] or ["  (no events listed)"]
    for e in trail.get("custody", []):
        sha = (e.get("details") or {}).get("content_sha256") or (e.get("details") or {}).get("sha256")
        if sha:
            out.append(f"    SHA-256 {sha} ({e['event_type']})")
    if trail.get("custody_note"):
        out.append(f"  NOTE: {trail['custody_note']}")
    out += ["", "REPORT INTEGRITY: the SHA-256 of this file is recorded in the custody store when the report is created",
            "(event report.created). Verify a copy by hashing it and comparing with that event or the Reports page."]
    return out


def _pdf(meta: dict, summary: dict, trail: dict | None = None) -> bytes:
    """Court-format PDF (cover, contents, numbered sections, tables, certificate template, signature block)."""
    return court_pdf(meta, summary, trail, DISCLAIMER)


def _xlsx(meta: dict, summary: dict, trail: dict | None = None) -> bytes:
    trail = trail or {}
    obs = summary["observed"]
    sheets = [
        (
            "Cover",
            cover_rows(meta, summary, DISCLAIMER),
        ),
        (
            "Report",
            [["Field", "Value"]]
            + [[k, str(v)] for k, v in meta.items()]
            + [["disclaimer", DISCLAIMER]],
        ),
        ("Observed", [["Measure", "Value"]] + [[k, str(v)] for k, v in obs.items()]),
        (
            "Sites",
            [["identifier", "site_name", "site_key", "event_count", "source_record_ids"]]
            + [
                [
                    e["entity_index"] + 1,
                    s["site_name"],
                    s["site_key"],
                    s["event_count"],
                    " ".join(s["record_ids"]),
                ]
                for e in summary["derived"]["per_entity"]
                for s in e["top_sites"]
            ],
        ),
    ]
    common = summary["derived"].get("common_towers")
    if isinstance(common, list):
        sheets.append(
            (
                "CommonSites",
                [["key", "site_name", "identifiers", "source_record_ids"]]
                + [
                    [
                        c["key"],
                        c["site"]["site_name"],
                        c["entity_count"],
                        " ".join(r for p in c["per_entity"] for r in p["record_ids"][:5]),
                    ]
                    for c in common
                ],
            )
        )
    colo = summary["derived"].get("co_location")
    if isinstance(colo, list):
        sheets.append(
            (
                "CoLocation",
                [["time_a", "time_b", "delta_seconds", "site", "record_a", "record_b"]]
                + [
                    [
                        o["a"]["time"],
                        o["b"]["time"],
                        o["delta_seconds"],
                        o["site"]["site_name"],
                        o["a"]["record_id"],
                        o["b"]["record_id"],
                    ]
                    for o in colo
                ],
            )
        )
    sheets.append(
        (
            "DataQuality",
            [["rule_id", "rule_version", "description", "count", "source_record_ids"]]
            + [
                [
                    f["rule_id"],
                    f["rule_version"],
                    f["description"],
                    f["count"],
                    " ".join(f["record_ids"]),
                ]
                for f in summary["derived"].get("anomalies") or []
            ],
        )
    )
    sheets.append(
        (
            "Limitations",
            [["kind", "text"]]
            + [["warning", w] for w in summary["system_warnings"]]
            + [["limitation", w] for w in summary["data_limitations"]],
        )
    )
    head = ["occurred_at", "event_type", "actor", "effective_identity", "target_type", "target_id", "outcome", "source_module", "event_id"]

    def event_row(e: dict) -> list:
        t = e.get("target") or {}
        return [e["occurred_at"], e["event_type"], e.get("actor"), e.get("effective_identity"), t.get("type"), t.get("id"),
                e.get("outcome"), e.get("source_module"), e["event_id"]]

    sheets.append(("AuditTrail", [head] + [event_row(e) for e in trail.get("audit", [])]
                   + ([["NOTE", trail["audit_note"]]] if trail.get("audit_note") else [])))
    sheets.append(("ChainOfCustody", [head + ["content_sha256"]]
                   + [event_row(e) + [(e.get("details") or {}).get("content_sha256") or (e.get("details") or {}).get("sha256")]
                      for e in trail.get("custody", [])]
                   + ([["NOTE", trail["custody_note"]]] if trail.get("custody_note") else [])))
    return render_xlsx(sheets)
