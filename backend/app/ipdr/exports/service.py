"""Build, sign, record and verify export packages (SEC-13, IPDR-11; ARCHITECTURE §7.4).

Package directory ``EXPORT_DIR/<export_id>/`` (files made read-only):

* ``export.csv`` + ``custody.csv`` | ``export.xlsx`` (sheets Data, Export, Custody) | ``export.pdf``
  (summary, data table, custody report, and a **draft** Section 63 BSA certificate template, SEC-D2);
* SEC-D2 presentation (``app.exports.present``): numbers shown ``+91 XXXXX XXXXX`` with the stored form in
  ``<column>_stored``; every UTC time column gets an ``<column>_ist`` column (the PDF table shows IST);
* ``manifest.json``: canonical JSON (sorted keys, UTF-8) describing the export: who, case, justification,
  recipient, source and normalised query (+ SHA-256), masking and grant, row count, columns, dataset
  versions, source batches with their custody records and ledger entries, every data file with size and
  SHA-256, the signing key fingerprint, and the admissibility disclaimer;
* ``manifest.sig``: base64 Ed25519 signature over the exact bytes of ``manifest.json``;
* ``signing_key.pub.pem``: the public key (its fingerprint is in the manifest and the DB).

``verify_package`` re-hashes every listed file and checks the signature against a **trusted** public
key (the system key by default), not only the copy in the package.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import shutil
import stat
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from openpyxl import Workbook
from openpyxl.styles import Font
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError

from app.ipdr import __version__
from app.ipdr.analytics.search import _iso
from app.ipdr.exports import pdf as P
from app.ipdr.exports import present as PR
from app.ipdr.exports import report as R
from app.ipdr.exports import signing
from app.ipdr.exports.sources import ExportData, ExportError, run_source
from app.ipdr.security.masking import MaskingPolicy

UTC = timezone.utc
DISCLAIMER = ("Prototype export (synthetic data in the demo). The SHA-256 hashes and the Ed25519 signature show that these files are "
              "unchanged since export by the holder of the signing key; they do not by themselves establish court "
              "admissibility. Identities are masked unless the manifest states an unmask grant. IP geolocation is "
              "approximate. Synthetic demo data does not prove compatibility with real operator formats.")
CUSTODY_COLUMNS = ["batch_id", "operator", "data_kind", "original_filename", "file_size_bytes", "sha256", "received_by",
                   "received_at", "transport", "legal_ref", "parser", "status", "attempt", "records_received",
                   "records_parsed", "records_rejected", "completed_at", "ledger_entries"]


@dataclass
class ExportResult:
    export_id: str
    directory: Path
    manifest: dict
    manifest_sha256: str
    signature: str
    row_count: int
    key_created: bool = False


# ============================================================================ helpers
def _cell(v):
    if v is None:
        return ""
    if isinstance(v, datetime):
        return _iso(v)
    if isinstance(v, (list, dict)):
        return json.dumps(v, sort_keys=True, default=str)
    return v


def csv_guard(v) -> tuple[object, bool]:
    """Neutralise spreadsheet formulas in CSV: a leading '=', '@', tab or CR, or '+'/'-' not followed by a
    digit, gets a leading apostrophe. E.164 numbers (+91…) and negative numbers stay unchanged."""
    if isinstance(v, str) and v and (v[0] in "=@\t\r" or (v[0] in "+-" and not (len(v) > 1 and v[1].isdigit()))):
        return "'" + v, True
    return v, False


def custody(conn, batch_ids: set[str]) -> list[dict]:
    if not batch_ids:
        return []
    rows = conn.execute(text("""
        SELECT b.id, o.code AS operator, b.data_kind, b.original_filename, b.file_size_bytes, b.sha256, b.received_by,
               b.received_at, b.transport, b.legal_ref, b.parser_name, b.parser_version, b.status, b.attempt,
               b.records_received, b.records_parsed, b.records_rejected, b.completed_at
          FROM ingest_batches b JOIN operators o ON o.id = b.operator_id
         WHERE b.id = ANY(CAST(:ids AS uuid[])) ORDER BY b.received_at, b.id"""), {"ids": sorted(batch_ids)}).all()
    ledger = {}
    for r in conn.execute(text("SELECT target_ref, seq, action, occurred_at, hash FROM audit_ledger "
                               "WHERE target_type = 'ingest_batch' AND target_ref = ANY(:ids) ORDER BY seq"),
                          {"ids": sorted(batch_ids)}):
        ledger.setdefault(r.target_ref, []).append({"seq": r.seq, "action": r.action, "occurred_at": _iso(r.occurred_at),
                                                    "hash": r.hash})
    return [{"batch_id": str(r.id), "operator": r.operator, "data_kind": r.data_kind,
             "original_filename": r.original_filename, "file_size_bytes": r.file_size_bytes, "sha256": r.sha256,
             "received_by": r.received_by, "received_at": _iso(r.received_at), "transport": r.transport,
             "legal_ref": r.legal_ref, "parser": f"{r.parser_name}/{r.parser_version}" if r.parser_name else None,
             "status": r.status, "attempt": r.attempt, "records_received": r.records_received,
             "records_parsed": r.records_parsed, "records_rejected": r.records_rejected,
             "completed_at": _iso(r.completed_at), "ledger_entries": ledger.get(str(r.id), [])} for r in rows]


def _sha(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest(), path.stat().st_size


# ============================================================================ writers
def _write_csv(d: Path, data: ExportData, rows: list[dict], cust: list[dict], cols: list[str]) -> tuple[list[str], int]:
    guarded = 0

    def write(path: Path, cols: list[str], items: list[dict]):
        nonlocal guarded
        with path.open("w", encoding="utf-8", newline="") as fh:
            w = csv.writer(fh, lineterminator="\n")
            w.writerow(cols)
            for r in items:
                out = []
                for c in cols:
                    v, g = csv_guard(_cell(r.get(c)))
                    guarded += g
                    out.append(v)
                w.writerow(out)

    write(d / "export.csv", cols, rows)
    write(d / "custody.csv", CUSTODY_COLUMNS, [{**c, "ledger_entries": len(c["ledger_entries"])} for c in cust])
    return ["export.csv", "custody.csv"], guarded


def _write_xlsx(d: Path, data: ExportData, rows: list[dict], cust: list[dict], meta: dict, cols: list[str]) -> list[str]:
    wb = Workbook()

    def sheet(ws, cols, items):
        ws.append(cols)
        for c in ws[1]:
            c.font = Font(bold=True)
        for r in items:
            ws.append([_cell(r.get(c)) for c in cols])
        for row in ws.iter_rows(min_row=2):
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    c.data_type = "s"          # plain text, never a formula
        ws.freeze_panes = "A2"

    ws = wb.active
    ws.title = "Data"
    sheet(ws, cols, rows)
    info = wb.create_sheet("Export")
    for k, v in meta.items():
        info.append([k, _cell(v)])
        if isinstance(info.cell(info.max_row, 2).value, str) and info.cell(info.max_row, 2).value.startswith("="):
            info.cell(info.max_row, 2).data_type = "s"
    sheet(wb.create_sheet("Custody"), CUSTODY_COLUMNS, [{**c, "ledger_entries": len(c["ledger_entries"])} for c in cust])
    wb.properties.title = f"IPDR export {meta['export_id']}"
    wb.properties.creator = "IPDR Analysis Module 3 (prototype)"
    wb.properties.created = datetime.fromisoformat(meta["created_at"].replace("Z", "+00:00")).replace(tzinfo=None)
    wb.properties.modified = wb.properties.created
    wb.save(d / "export.xlsx")
    return ["export.xlsx"]


def _write_pdf(d: Path, data: ExportData, rows: list[dict], cust: list[dict], meta: dict, pdf_cols: list[str]) -> list[str]:
    created = datetime.fromisoformat(meta["created_at"].replace("Z", "+00:00"))
    doc = P.PdfDocument(f"IPDR export {meta['export_id']}", author=meta["created_by"],
                        subject=f"Case {meta['case_ref']} - {data.source_type}", keywords="IPDR; export; IPDR-11",
                        created=created)
    mark = "MASKED" if meta["masked"] else (
        "UNMASKED (grant " + str(meta["grant_id"]) + ")" if meta.get("grant_id") else "UNMASKED (masking switched off)")
    doc.header_fn = lambda i, n: [                                # E20 (owner): no page header, footer only
        ("text", P.MARGIN, 18, "Prototype - not production. A hash or signature alone does not establish "
                               "admissibility. Times in IST (UTC+05:30); UTC in CSV/XLSX and the signed manifest.", 6.5, False)]
    doc.new_page()
    y = P.PAGE_H - 50
    doc.text(P.MARGIN, y, "Export summary", size=13, bold=True)
    y -= 22
    summary = [("Export id", meta["export_id"]), ("Created", f"{meta['created_at']} UTC ({PR.ist(meta['created_at'])})"),
               ("Created by", meta["created_by"]),
               ("Case", meta["case_ref"]), ("Justification", meta["justification"]), ("Recipient", meta["recipient"] or "-"),
               ("Source", data.source_type), ("Query SHA-256", meta["query_sha256"]), ("Rows", meta["row_count"]),
               ("Masking", mark), ("Dataset versions", json.dumps(data.datasets, sort_keys=True, default=str)),
               ("Source batches", len(cust)), ("Signing key", meta["key_fingerprint"])]
    for k, v in summary:
        doc.text(P.MARGIN, y, k, size=8.5, bold=True)
        doc.text(P.MARGIN + 110, y, P.fit(v, P.PAGE_W - 2 * P.MARGIN - 110, 8.5), size=8.5)
        y -= 13
    y -= 6
    doc.text(P.MARGIN, y, "Query", size=8.5, bold=True)
    y -= 12
    for line in json.dumps(data.query, sort_keys=True, indent=1, default=str).splitlines()[:30]:
        doc.text(P.MARGIN + 10, y, P.fit(line, P.PAGE_W - 2 * P.MARGIN - 10, 7), size=7)
        y -= 9
    y -= 6
    for chunk in [DISCLAIMER[i:i + 190] for i in range(0, len(DISCLAIMER), 190)]:
        doc.text(P.MARGIN, y, chunk, size=7)
        y -= 9
    P.table_pages(doc, f"Data ({len(rows)} rows; {len(pdf_cols)} of {len(data.columns)} columns, times in IST - "
                       "all columns and UTC times are in CSV/XLSX)", pdf_cols,
                  [[_cell(r.get(c)) for c in pdf_cols] for r in rows])
    P.table_pages(doc, "Chain of custody: source batches", ["batch_id", "data_kind", "original_filename", "sha256",
                                                            "received_by", "received_at", "parser", "status", "ledger"],
                  [[c["batch_id"], c["data_kind"], c["original_filename"], c["sha256"], c["received_by"],
                    c["received_at"], c["parser"], c["status"], len(c["ledger_entries"])] for c in cust], size=6)
    doc.new_page()                                    # SEC-D2: draft certificate template (legal review pending)
    y = P.PAGE_H - 50
    for text_, size, bold in PR.certificate_lines(meta, data.query, cust, data.datasets):
        for chunk in [text_[i:i + int((P.PAGE_W - 2 * P.MARGIN) / (size * P.CHAR_W))] for i in range(0, max(len(text_), 1),
                      int((P.PAGE_W - 2 * P.MARGIN) / (size * P.CHAR_W)))]:
            doc.text(P.MARGIN, y, chunk, size=size, bold=bold)
            y -= size * 1.5
        y -= 2
    (d / "export.pdf").write_bytes(doc.to_bytes())
    return ["export.pdf"]


# ============================================================================ create / verify
def create_export(conn, settings, *, actor_username: str, user_id: int, case_ref: str, case_id: int,
                  source_type: str, params: dict, fmt: str, justification: str, recipient: str | None,
                  policy: MaskingPolicy) -> ExportResult:
    """Run the source, write and sign the package, insert the ``exports`` row. Runs inside the caller's
    transaction; the caller audits. On any failure the package directory is removed."""
    if fmt not in ("csv", "xlsx", "pdf"):
        raise ExportError("format must be csv, xlsx or pdf")
    if len((justification or "").strip()) < 20:
        raise ExportError("justification must be at least 20 characters")
    data = run_source(conn, source_type, params, max_rows=settings.EXPORT_MAX_ROWS, max_days=settings.SEARCH_MAX_DAYS)
    report = None
    if data.report is not None:                     # E18: case report (sections), PDF or XLSX only
        if fmt == "csv":
            raise ExportError("a case report is produced as PDF or XLSX")
        report = R.mask(data.report, policy)
        rows, cols, pdf_cols = [], list(data.columns), []
    else:
        if fmt == "pdf" and len(data.rows) > settings.EXPORT_PDF_MAX_ROWS:
            raise ExportError(f"PDF exports are limited to {settings.EXPORT_PDF_MAX_ROWS} rows "
                              f"({len(data.rows)} found); use CSV or XLSX")
        rows = [policy.apply(r) for r in data.rows]
        cols, pdf_cols, rows = PR.present(data.columns, data.pdf_columns, rows)     # SEC-D2 (India display)
    n_rows = R.row_count(report) if report is not None else len(rows)
    # 0021 (E10): unmasked without a grant only because masking is switched off on the server
    basis = "masking_off" if policy.unmasked and policy.grant_id is None else None
    cust = custody(conn, data.batches)
    key, key_created = signing.ensure_key(settings.EXPORT_SIGNING_KEY)
    pub = key.public_key()
    fp = signing.fingerprint(pub)
    export_id = str(uuid.uuid4())
    created = datetime.now(UTC).replace(microsecond=0)
    qsha = hashlib.sha256(json.dumps({"source": source_type, "query": data.query}, sort_keys=True,
                                     default=str).encode()).hexdigest()
    meta = {"export_id": export_id, "created_at": _iso(created), "created_by": actor_username, "case_ref": case_ref,
            "justification": justification.strip(), "recipient": recipient, "source_type": source_type,
            "query_sha256": qsha, "row_count": n_rows, "masked": not policy.unmasked,
            "grant_id": str(policy.grant_id) if policy.grant_id else None, "key_fingerprint": fp, "format": fmt,
            "unmask_basis": basis}
    d = Path(settings.EXPORT_DIR) / export_id
    d.mkdir(parents=True, exist_ok=False)
    try:
        guarded = 0
        if report is not None:
            title = conn.execute(text("SELECT title FROM case_links WHERE id = :c"), {"c": case_id}).scalar() or ""
            names = (R.write_pdf if fmt == "pdf" else R.write_xlsx)(d, report, cust, meta, title)
        elif fmt == "csv":
            names, guarded = _write_csv(d, data, rows, cust, cols)
        elif fmt == "xlsx":
            names = _write_xlsx(d, data, rows, cust, meta, cols)
        else:
            names = _write_pdf(d, data, rows, cust, meta, pdf_cols)
        files = []
        for n in names:
            h, size = _sha(d / n)
            files.append({"name": n, "bytes": size, "sha256": h})
        manifest = {**meta, "manifest_version": 1, "application": f"ipdr-analysis {__version__} (prototype)",
                    "masking_reason": policy.reason, "query": data.query, "columns": cols,
                    "presentation": {"numbers": "+91 XXXXX XXXXX; stored form in <column>_stored",
                                     "times": "UTC (ISO 8601) with <column>_ist (DD-MM-YYYY HH:MM:SS IST)",
                                     "pdf_certificate": PR.DRAFT_LABEL if fmt == "pdf" else None},
                    "datasets": data.datasets, "source_batches": cust, "files": files,
                    "csv_formula_guard": {"applied": fmt == "csv", "cells_prefixed": guarded},
                    "signature": {"algorithm": "Ed25519", "file": "manifest.sig", "public_key_file": "signing_key.pub.pem",
                                  "signed_bytes": "manifest.json"},
                    "disclaimer": DISCLAIMER,
                    **({"report": {"subject_type": report["subject"]["type"],
                                   "sections": [{"id": s["id"], "title": s["title"],
                                                 "rows": sum(len(t["rows"]) for t in s["tables"])} for s in report["sections"]],
                                   "summary_of_findings": R.findings(report)}} if report is not None else {})}
        mbytes = json.dumps(manifest, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode()
        (d / "manifest.json").write_bytes(mbytes)
        sig = signing.sign(key, mbytes)
        (d / "manifest.sig").write_text(sig + "\n", encoding="ascii")
        (d / "signing_key.pub.pem").write_bytes(signing.public_pem(pub))
        msha = hashlib.sha256(mbytes).hexdigest()
        conn.execute(text(
            "INSERT INTO exports (id, case_id, created_by, created_at, source_type, format, query, query_sha256, row_count, "
            "masked, grant_id, justification, recipient, storage_path, files, manifest_sha256, signature, key_fingerprint, "
            "unmask_basis) "
            "VALUES (:id, :case, :by, :at, :src, :fmt, CAST(:q AS jsonb), :qsha, :n, :masked, :grant, :just, :rcpt, :path, "
            "CAST(:files AS jsonb), :msha, :sig, :fp, :basis)"),
            {"id": export_id, "case": case_id, "by": user_id, "at": created, "src": source_type, "fmt": fmt,
             "q": json.dumps(data.query, default=str), "qsha": qsha, "n": n_rows, "masked": not policy.unmasked,
             "grant": policy.grant_id, "just": justification.strip(), "rcpt": recipient, "path": export_id,
             "basis": basis,
             "files": json.dumps(files + [{"name": "manifest.json", "bytes": len(mbytes), "sha256": msha},
                                          {"name": "manifest.sig"}, {"name": "signing_key.pub.pem"}]),
             "msha": msha, "sig": sig, "fp": fp})
        for f in d.iterdir():
            os.chmod(f, stat.S_IREAD)
        return ExportResult(export_id, d, manifest, msha, sig, n_rows, key_created)
    except Exception:
        remove_package(d)
        raise


def delete_export(conn, settings, export_id: uuid.UUID, *, reason: str, actor, client_ip: str | None = None) -> dict:
    """Delete an export (owner request 2026-11-12, E20): the record becomes a tombstone through
    ``ipdr_delete_export`` (who, when, why; every hash stays), the deletion is audited (``export.delete``) in the same
    transaction, and the caller removes the package files after the commit (:func:`remove_package`)."""
    from app.ipdr.security import audit
    reason = (reason or "").strip()
    if len(reason) < 5:
        raise ExportError("a reason of at least 5 characters is required to delete an export")
    r = conn.execute(text("SELECT e.id, e.storage_path, e.deleted_at, e.source_type, e.format, e.manifest_sha256, "
                          "c.case_ref FROM exports e JOIN case_links c ON c.id = e.case_id WHERE e.id = :i"),
                     {"i": export_id}).first()
    if r is None:
        raise LookupError(f"no export {export_id}")
    if r.deleted_at is not None:
        raise ExportError(f"export {export_id} is already deleted")
    try:                                              # the function re-checks "not deleted yet" atomically
        with conn.begin_nested():
            conn.execute(text("SELECT ipdr_delete_export(:i, :by, :why)"),
                         {"i": export_id, "by": actor.username, "why": reason[:500]})
    except DBAPIError as exc:
        if getattr(exc.orig, "sqlstate", None) == "P0002":                       # no_data_found: deleted meanwhile
            raise ExportError(f"export {export_id} is already deleted") from None
        raise
    audit.append(conn, actor, "export.delete", target_type="export", target_ref=str(export_id), case_ref=r.case_ref,
                 justification=reason[:500], client_ip=client_ip,
                 details={"source": r.source_type, "format": r.format, "manifest_sha256": r.manifest_sha256,
                          "package_removed": True})
    return {"export_id": str(export_id), "status": "deleted", "storage_path": r.storage_path}


def remove_package(d: Path) -> None:
    if d.exists():
        for f in d.iterdir():
            os.chmod(f, stat.S_IWRITE | stat.S_IREAD)
        shutil.rmtree(d, ignore_errors=True)


def verify_package(directory: Path, trusted_public_pem: bytes | None = None) -> dict:
    """Check every listed file and the manifest signature. The signature is checked against
    ``trusted_public_pem`` when given (recommended), otherwise against the copy in the package."""
    d = Path(directory)
    problems, files = [], []
    try:
        mbytes = (d / "manifest.json").read_bytes()
        manifest = json.loads(mbytes)
        sig = (d / "manifest.sig").read_text(encoding="ascii").strip()
    except (OSError, ValueError) as exc:
        return {"valid": False, "signature_ok": False, "problems": [f"cannot read manifest/signature: {exc}"], "files": []}
    embedded = (d / "signing_key.pub.pem").read_bytes() if (d / "signing_key.pub.pem").exists() else None
    pem = trusted_public_pem or embedded
    sig_ok = False
    if pem is None:
        problems.append("no public key available")
    else:
        pub = signing.load_public(pem)
        fp = signing.fingerprint(pub)
        if fp != manifest.get("key_fingerprint"):
            problems.append(f"key fingerprint {fp} does not match the manifest ({manifest.get('key_fingerprint')})")
        sig_ok = signing.verify(pub, mbytes, sig)
        if not sig_ok:
            problems.append("manifest signature is not valid")
    if trusted_public_pem is not None and embedded is not None and embedded.strip() != trusted_public_pem.strip():
        problems.append("the public key in the package differs from the trusted key")
    for f in manifest.get("files", []):
        p = d / f["name"]
        if not p.exists():
            problems.append(f"missing file {f['name']}")
            files.append({**f, "ok": False})
            continue
        h, size = _sha(p)
        ok = h == f["sha256"] and size == f["bytes"]
        if not ok:
            problems.append(f"{f['name']}: SHA-256/size mismatch (expected {f['sha256']}, found {h})")
        files.append({"name": f["name"], "sha256": h, "bytes": size, "ok": ok})
    return {"valid": not problems, "signature_ok": sig_ok, "manifest_sha256": hashlib.sha256(mbytes).hexdigest(),
            "export_id": manifest.get("export_id"), "key_fingerprint": manifest.get("key_fingerprint"),
            "problems": problems, "files": files}
