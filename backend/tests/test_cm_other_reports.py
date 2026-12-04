"""Check a report file: the IPDR and CDR reports are recognised like case reports (byte for byte), and every PDF is
saved as <case>-<kind>-<number>-v<version>.pdf. The IPDR/CDR tables are small stand-ins here (only what the check reads);
everything rolls back with the test. All data is fictional."""

import hashlib

from sqlalchemy import text
from test_cm_reports_audit import team, verify_file

from app.core.report_names import report_file_name

IPDR_PDF = b"%PDF-1.4 fictional ipdr export report"
CDR_ANALYSIS_PDF = b"%PDF-1.4 fictional cdr analysis report"
CDR_LOCATION_PDF = b"%PDF-1.4 fictional cdr location report"
FOREIGN_PDF = b"%PDF-1.4 fictional report of another organisation"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stand_ins(session, case_ref: str, other_case_ref: str) -> None:
    session.execute(text("""
        CREATE SCHEMA IF NOT EXISTS ipdr;
        CREATE SCHEMA IF NOT EXISTS cdr;
        CREATE TABLE ipdr.app_user (id bigint PRIMARY KEY, username text);
        CREATE TABLE ipdr.case_links (id bigint PRIMARY KEY, case_ref text);
        CREATE TABLE ipdr.exports (id uuid PRIMARY KEY, case_id bigint, created_by bigint, created_at timestamptz DEFAULT now(),
            source_type text, row_count bigint, masked boolean, key_fingerprint text, files jsonb, deleted_at timestamptz);
        CREATE TABLE cdr.audit_events (event_id bigserial PRIMARY KEY, occurred_at timestamptz DEFAULT now(), analyst_id text,
            case_id text, action_type text, parameters jsonb);
        CREATE TABLE cdr.d3_file_object (file_id uuid PRIMARY KEY, purpose text, status text, case_id text, declared_media_type text,
            size_bytes bigint, content_sha256 text, created_by text, created_at timestamptz DEFAULT now());
    """))
    session.execute(text("INSERT INTO ipdr.app_user VALUES (1, 'ipdr.officer')"))
    session.execute(text("INSERT INTO ipdr.case_links VALUES (1, :a), (2, :b)"), {"a": case_ref, "b": other_case_ref})
    files = '[{"name": "report.pdf", "bytes": 5, "sha256": "%s"}, {"name": "manifest.json", "bytes": 5, "sha256": "%s"}]'
    session.execute(text("INSERT INTO ipdr.exports (id, case_id, created_by, source_type, row_count, masked, key_fingerprint, files) "
                         "VALUES (gen_random_uuid(), 1, 1, 'case_report', 12, true, 'ab12cd', CAST(:f AS jsonb))"),
                    {"f": files % (sha(IPDR_PDF), "0" * 64)})
    session.execute(text("INSERT INTO cdr.audit_events (analyst_id, case_id, action_type, parameters) VALUES "
                         "('cdr.analyst', :c, 'report.export', CAST(:p AS jsonb))"),
                    {"c": case_ref, "p": '{"format": "pdf", "sha256": "%s", "file_name": "%s-CDR-0001-v1.pdf"}' % (sha(CDR_ANALYSIS_PDF), case_ref)})
    session.execute(text("INSERT INTO cdr.d3_file_object (file_id, purpose, status, case_id, declared_media_type, size_bytes, content_sha256, created_by) "
                         "VALUES (gen_random_uuid(), 'report', 'final', :c, 'application/pdf', 99, :h, 'cdr.analyst')"),
                    {"c": case_ref, "h": sha(CDR_LOCATION_PDF)})
    # a report of a case that belongs to nobody in this organisation
    session.execute(text("INSERT INTO ipdr.exports (id, case_id, created_by, source_type, row_count, masked, key_fingerprint, files) "
                         "VALUES (gen_random_uuid(), 2, 1, 'case_report', 1, true, 'ff', CAST(:f AS jsonb))"),
                    {"f": files % (sha(FOREIGN_PDF), "1" * 64)})
    session.commit()


def test_ipdr_and_cdr_reports_are_recognised_byte_for_byte(cm_client, db_session):
    t = team(cm_client)
    stand_ins(db_session, t.case, "KH-9999-0001")

    ipdr = verify_file(t.lead, IPDR_PDF)
    assert ipdr["result"] == "match" and ipdr["report"] is None and "IPDR export report" in ipdr["message"]
    assert ipdr["other_report"]["kind"] == "ipdr_export" and ipdr["other_report"]["case_display_id"] == t.case
    assert ipdr["other_report"]["generated_by"] == "ipdr.officer"
    assert {"label": "Personal data", "value": "masked"} in ipdr["other_report"]["facts"]

    analysis = verify_file(t.lead, CDR_ANALYSIS_PDF)
    assert analysis["result"] == "match" and analysis["other_report"]["kind"] == "cdr_analysis"
    assert analysis["other_report"]["generated_by"] == "cdr.analyst"
    assert {"label": "Report", "value": f"{t.case}-CDR-0001-v1.pdf"} in analysis["other_report"]["facts"]

    location = verify_file(t.lead, CDR_LOCATION_PDF)
    assert location["result"] == "match" and location["other_report"]["kind"] == "cdr_location"

    # one changed byte, or a PDF nobody generated: not recognised, and nothing is said about why
    for data in (IPDR_PDF + b" ", b"%PDF-1.4 something else"):
        unknown = verify_file(t.lead, data)
        assert unknown["result"] == "unknown" and unknown["other_report"] is None and unknown["report"] is None

    # a report of a case that isn't of this organisation is not recognised
    assert verify_file(t.lead, FOREIGN_PDF)["result"] == "unknown"


def test_a_match_shows_no_details_to_someone_outside_the_case(cm_client, db_session):
    t = team(cm_client)
    stand_ins(db_session, t.case, "KH-9999-0001")
    outsider = cm_client("inv.outsider")
    seen = verify_file(outsider, CDR_ANALYSIS_PDF)
    assert seen["result"] == "match" and seen["other_report"] is None and "don't have access" in seen["message"]


def test_the_check_still_works_when_the_other_parts_are_not_installed(cm_client):
    t = team(cm_client)
    assert verify_file(t.lead, IPDR_PDF)["result"] == "unknown"



def test_every_pdf_is_named_after_its_case():
    assert report_file_name("KH-2026-0007", "IPDR", 1) == "KH-2026-0007-IPDR-0001-v1.pdf"
    assert report_file_name("KH-2026-0007", "CDR", 12, ext="xlsx") == "KH-2026-0007-CDR-0012-v1.xlsx"
    assert report_file_name("KH-2026-0007", "CDRL", 3) == "KH-2026-0007-CDRL-0003-v1.pdf"
    assert report_file_name("a/b c", "RPT", 1) == "a_b_c-RPT-0001-v1.pdf"
