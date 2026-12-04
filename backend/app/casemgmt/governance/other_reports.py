"""Is a submitted PDF, byte for byte, a report of the IPDR or the CDR part of Knight Hawk?

Case-management reports are recorded in ``report_exports`` (see reports.py). The other two parts record their PDFs
where they make them, and each record carries the file's SHA-256:

* IPDR: ``ipdr.exports.files`` lists every file of a signed export package with its hash.
* CDR analysis report: the audit event ``report.export`` carries ``sha256`` (written after the file exists).
* CDR location report: the write-once file store, ``cdr.d3_file_object.content_sha256``.

Nothing is kept of the submitted file and nothing is changed here: this only reads. A match counts only when its case
(the ``KH-...`` id every part shares) is a case of the user's organisation, and its details are shown only when the user
may open that case. If a part's tables can't be read (not installed, or no right to read them) the lookup is skipped, so
the case-management check never fails because of it.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from app.casemgmt.access import case_condition
from app.casemgmt.models import CaseFamily
from app.db.models import User

log = logging.getLogger(__name__)

IPDR_SQL = text("""
SELECT e.id::text AS ref, c.case_ref, e.created_at, e.masked, e.source_type, e.row_count, e.key_fingerprint, e.deleted_at,
       f.item ->> 'name' AS file_name, u.username
FROM ipdr.exports e
JOIN ipdr.case_links c ON c.id = e.case_id
LEFT JOIN ipdr.app_user u ON u.id = e.created_by
CROSS JOIN LATERAL jsonb_array_elements(e.files) AS f(item)
WHERE f.item ->> 'sha256' = :sha AND lower(f.item ->> 'name') LIKE '%.pdf'
ORDER BY e.created_at LIMIT 1""")

CDR_ANALYSIS_SQL = text("""
SELECT event_id::text AS ref, case_id AS case_ref, occurred_at, analyst_id, parameters
FROM cdr.audit_events
WHERE action_type = 'report.export' AND parameters ->> 'sha256' = :sha AND parameters ->> 'format' = 'pdf'
ORDER BY occurred_at LIMIT 1""")

CDR_LOCATION_SQL = text("""
SELECT file_id::text AS ref, case_id AS case_ref, created_at, created_by, size_bytes
FROM cdr.d3_file_object
WHERE purpose = 'report' AND status = 'final' AND content_sha256 = :sha AND declared_media_type LIKE '%pdf'
ORDER BY created_at LIMIT 1""")


@dataclass
class OtherReport:
    kind: str  # ipdr_export, cdr_analysis, cdr_location
    kind_label: str
    case_ref: str  # the KH-... id
    generated_by: str | None
    generated_at: Any
    facts: list[tuple[str, str]] = field(default_factory=list)
    family: CaseFamily | None = None
    may_see: bool = False


def _row(session: Session, sql, sha256: str):
    """One row, or None: a part that is missing or unreadable is simply not searched."""
    try:
        with session.begin_nested():
            return session.execute(sql, {"sha": sha256}).mappings().first()
    except DBAPIError as exc:
        log.info("other-report lookup skipped: %s", type(exc.orig).__name__ if exc.orig else type(exc).__name__)
        return None


def _family(session: Session, user: User, case_ref: str | None) -> CaseFamily | None:
    if not case_ref or not user.organization_id:
        return None
    return session.scalar(select(CaseFamily).where(CaseFamily.display_id == case_ref, CaseFamily.organization_id == user.organization_id))


def _may_open(session: Session, user: User, family: CaseFamily) -> bool:
    return session.scalar(select(CaseFamily.id).where(CaseFamily.id == family.id, case_condition(user))) is not None


def _when(value) -> str:
    return value.isoformat(timespec="seconds") if hasattr(value, "isoformat") else str(value)


def find(session: Session, user: User, sha256: str) -> OtherReport | None:
    """The IPDR or CDR report with exactly this content, in the user's organisation; None when there is none."""
    found: OtherReport | None = None
    row = _row(session, IPDR_SQL, sha256)
    if row is not None:
        facts = [("Export", row["ref"]), ("File", row["file_name"]), ("Source", row["source_type"]), ("Rows", str(row["row_count"])),
                 ("Personal data", "masked" if row["masked"] else "unmasked"), ("Signing key", row["key_fingerprint"])]
        if row["deleted_at"] is not None:
            facts.append(("Note", "The export package was deleted later; this PDF is still the one it contained."))
        found = OtherReport("ipdr_export", "IPDR export report", row["case_ref"], row["username"], row["created_at"], facts)
    if found is None:
        row = _row(session, CDR_ANALYSIS_SQL, sha256)
        if row is not None:
            p = row["parameters"] or {}
            facts = [("Report", p.get("file_name") or "CDR analysis report"),
                     ("Covers", f"number {p['number']}" if p.get("number") else "the whole case")]
            if p.get("start") or p.get("end"):
                facts.append(("Period", f"{p.get('start') or 'start'} to {p.get('end') or 'now'}"))
            found = OtherReport("cdr_analysis", "CDR analysis report", row["case_ref"], row["analyst_id"], row["occurred_at"], facts)
    if found is None:
        row = _row(session, CDR_LOCATION_SQL, sha256)
        if row is not None:
            found = OtherReport("cdr_location", "CDR location report", row["case_ref"], row["created_by"], row["created_at"],
                                [("Report", row["ref"]), ("Size", f"{row['size_bytes']} bytes")])
    if found is None:
        return None
    found.family = _family(session, user, found.case_ref)
    if found.family is None:  # not a case of this organisation: as if there were no such report
        return None
    found.may_see = _may_open(session, user, found.family)
    return found


def view(other: OtherReport) -> dict:
    """The part of a match the user may see (the schema OtherReport of the API)."""
    return {"kind": other.kind, "kind_label": other.kind_label, "case_display_id": other.case_ref, "case_id": other.family.id,
            "generated_by": other.generated_by, "generated_at": other.generated_at,
            "facts": [{"label": a, "value": b} for a, b in other.facts]}
