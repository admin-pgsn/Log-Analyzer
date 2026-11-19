"""File intake through the web UI (SEC-21, IPDR-01). All endpoints need ``ingest.manage`` (admin).

* ``GET  /api/v1/ingest/options``: operators, data kinds, transports, size limit.
* ``POST /api/v1/ingest/upload``: the request body is the raw file (``application/octet-stream``); the custody
  details are query parameters. Optional ``case_ref`` (E9): an open case; a workbook must name it, another file is
  recorded under it. The file is streamed to a staging folder (size limit enforced while reading),
  then received exactly like ``python -m app.ingest ingest``: SHA-256, duplicate refusal, read-only evidence copy,
  custody record, audit entry under the signed-in user, and processing in one transaction.
* ``GET  /api/v1/ingest/batches``: recent batches (custody and processing metadata only).
* ``GET  /api/v1/ingest/batches/{id}``: one batch with its reject counts per reason code.
* ``POST /api/v1/ingest/batches/{id}/retry``: re-run a failed or interrupted batch (same custody record).
* ``POST /api/v1/ingest/batches/{id}/delete`` (owner request 2026-11-11): delete an uploaded file's data with a
  reason (``{"reason": "..."}``); the custody record stays as a tombstone and the action is audited. Deleted batches
  are left out of ``GET /batches`` unless ``include_deleted=true``.

Administrators do not read subscriber data (ARCHITECTURE §7.2): responses carry counts, reason codes and custody
fields, never parsed rows or the raw excerpts of rejected lines. A raw body instead of multipart keeps the
backend free of an extra parsing dependency.
"""
from __future__ import annotations

import re
import shutil
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.ipdr.api.deps import client_ip, require
from app.ipdr.ingest.parsers.case_workbook import WorkbookError
from app.ipdr.ingest.workbook import import_workbook
from app.ipdr.ingest.parsers import FLOW_KINDS, PARSERS
from app.ipdr.ingest.service import (
    SUPPORTED_TRANSPORTS, DuplicateFileError, IngestError, ProcessResult, delete_batch, ingest_file,
    process_batch,
)
from app.ipdr.security.accounts import Principal
from app.ipdr.security.permissions import INGEST_MANAGE

router = APIRouter(prefix="/api/v1/ingest", tags=["ingest"])

STAGING = ".staging"
CHUNK = 1 << 20
_BAD_NAME = re.compile(r'[\x00-\x1f\x7f<>:"/\\|?*]')
WORKBOOK_KIND = "case_workbook"
KIND_LABELS = {
    WORKBOOK_KIND: "Case workbook (.xlsx: subscribers, cells, sessions, CGNAT, IPDR, CDR, artefacts, GeoIP, TI)",
    "ipdr_csv": "IPDR sessions (CSV, documented format)",
    "cgnat_log": "CGNAT port-block log (ALLOC/RELEASE)",
    "radius_acct": "RADIUS accounting (detail file)",
    "cdr_csv": "CDR (CSV, documented format)",
    "pgw_cdr": "3GPP PGW-CDR (ASN.1 BER)",
    "netflow_v5": "NetFlow v5 capture (pcap)",
    "netflow_v9": "NetFlow v9 capture (pcap)",
    "ipfix": "IPFIX capture (pcap)",
    "sflow": "sFlow capture (pcap)",
}


def safe_filename(raw: str) -> str:
    """The base name of the uploaded file, refused if it is empty, a dot name or contains path/control characters."""
    name = re.split(r"[\\/]", raw or "")[-1].strip()
    if not name or name in (".", "..") or len(name) > 255 or _BAD_NAME.search(name):
        raise HTTPException(422, "invalid file name (no path, control or reserved characters; at most 255 characters)")
    return name


def _result(proc: ProcessResult) -> dict:
    return {"status": proc.status, "received": proc.received, "parsed": proc.parsed, "rejected": proc.rejected,
            "rows": proc.rows, "reject_reasons": proc.reject_reasons, "ti_matches": proc.ti_matches,
            "identity_flags": proc.identity_flags, "error": proc.error}


# SEC-D1: India-rule flags of the batch's rows (records are kept and flagged, never dropped), computed with the same
# SQL function as Search so the intake report and Search always agree.
_FLAGS_SQL = """
SELECT flag, count(*) AS n FROM (
    SELECT unnest(ipdr_identity_flags(msisdn, imsi, imei)) AS flag FROM ipdr_flow WHERE ingest_batch_id = :id
    UNION ALL
    SELECT unnest(ipdr_identity_flags(msisdn, imsi, imei)) FROM aaa_session WHERE ingest_batch_id = :id
    UNION ALL
    SELECT unnest(ipdr_identity_flags(a_msisdn, imsi, imei)) FROM cdr_record WHERE ingest_batch_id = :id
) AS f GROUP BY flag ORDER BY flag
"""


@router.get("/options")
def options(request: Request, p: Principal = Depends(require(INGEST_MANAGE))):
    with request.app.state.engine.connect() as conn:
        ops = conn.execute(text("SELECT code, name, operator_type FROM operators WHERE active ORDER BY code")).all()
    kinds = [{"kind": k, "label": KIND_LABELS.get(k, k), "flow_capture": k in FLOW_KINDS,
              "needs_operator": k != WORKBOOK_KIND}
             for k in [WORKBOOK_KIND, *sorted(k for k in PARSERS if k != WORKBOOK_KIND)]]
    return {"operators": [{"code": o.code, "name": o.name, "type": o.operator_type} for o in ops],
            "kinds": kinds, "transports": list(SUPPORTED_TRANSPORTS),
            "max_upload_mb": request.app.state.settings.INGEST_MAX_UPLOAD_MB}


@router.post("/upload", status_code=201)
async def upload(
    request: Request,
    filename: str = Query(min_length=1, max_length=512),
    operator: str | None = Query(default=None, max_length=32),
    kind: str = Query(min_length=1, max_length=16),
    received_by: str = Query(min_length=1, max_length=200),
    transport: str = Query(default="portal", max_length=64),
    legal_ref: str | None = Query(default=None, max_length=200),
    case_ref: str | None = Query(default=None, max_length=128),
    p: Principal = Depends(require(INGEST_MANAGE)),
):
    settings = request.app.state.settings
    name = safe_filename(filename)
    # E9 (2026-11-11): the case chosen on the screen. It must be an open case; a workbook must name that case, any
    # other file is recorded under it (as its legal reference unless one is given).
    case_ref = (case_ref or "").strip() or None
    if p.allowed_cases is not None:       # a token limited to some cases: only those, and a workbook must say which
        if case_ref is None and kind == WORKBOOK_KIND:
            raise HTTPException(422, "choose the case this upload is for")
        if case_ref is not None and not p.may_open(case_ref):
            raise HTTPException(422, f"case {case_ref} is not an open case")
    if case_ref:
        with request.app.state.engine.connect() as conn:
            status = conn.execute(text("SELECT status FROM case_links WHERE case_ref = :c"), {"c": case_ref}).scalar()
        if status != "open":
            raise HTTPException(422, f"case {case_ref} is not an open case")
        if kind != WORKBOOK_KIND and not (legal_ref or "").strip():
            legal_ref = case_ref
    limit = settings.INGEST_MAX_UPLOAD_MB * 1024 * 1024
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > limit:
        raise HTTPException(413, f"file larger than the limit of {settings.INGEST_MAX_UPLOAD_MB} MB")
    if not received_by.strip():
        raise HTTPException(422, "received_by is required (chain of custody)")

    stage_dir = settings.INTAKE_DIR / STAGING / uuid.uuid4().hex
    stage_dir.mkdir(parents=True)
    staged = stage_dir / name
    try:
        size = 0
        with staged.open("wb") as fh:
            async for chunk in request.stream():
                size += len(chunk)
                if size > limit:
                    raise HTTPException(413, f"file larger than the limit of {settings.INGEST_MAX_UPLOAD_MB} MB")
                fh.write(chunk)
        if size == 0:
            raise HTTPException(422, "the file is empty")
        if kind == WORKBOOK_KIND:
            try:
                out = await run_in_threadpool(
                    import_workbook, request.app.state.engine, settings, staged, received_by=received_by,
                    legal_ref=(legal_ref or "").strip() or None, transport=transport, actor=p.actor, principal=p,
                    client_ip=client_ip(request), operator_code=(operator or "").strip() or None,
                    expected_case=case_ref)
            except DuplicateFileError as exc:
                raise HTTPException(409, str(exc)) from None
            except (IngestError, WorkbookError, ValueError) as exc:
                raise HTTPException(422, str(exc)) from None
            return {"filename": name, **out}
        if not operator:
            raise HTTPException(422, "operator is required for this data kind")
        try:
            intake, proc = await run_in_threadpool(
                ingest_file, request.app.state.engine, settings, staged, operator_code=operator, data_kind=kind,
                received_by=received_by, legal_ref=(legal_ref or "").strip() or None, transport=transport,
                actor=p.actor)
        except DuplicateFileError as exc:
            raise HTTPException(409, str(exc)) from None   # names the existing batch and the SHA-256
        except (IngestError, ValueError) as exc:
            raise HTTPException(422, str(exc)) from None
    finally:
        shutil.rmtree(stage_dir, ignore_errors=True)
    return {"batch_id": str(intake.batch_id), "sha256": intake.sha256, "bytes": intake.size, "filename": name,
            **_result(proc)}


_BATCH_SQL = (
    "SELECT b.id, o.code AS operator, b.data_kind, b.original_filename, b.file_size_bytes, b.sha256, b.legal_ref, "
    "b.received_by, b.received_at, b.transport, b.parser_name, b.parser_version, b.status, b.attempt, "
    "b.records_received, b.records_parsed, b.records_rejected, b.error_detail, b.started_at, b.completed_at, "
    "b.source_kind, b.deleted_at, b.deleted_by, b.delete_reason FROM ingest_batches b JOIN operators o ON o.id = b.operator_id "
)


def _batch(r) -> dict:
    iso = lambda v: v.isoformat() if v else None   # noqa: E731
    return {"id": str(r.id), "operator": r.operator, "kind": r.data_kind, "source": r.source_kind,
            "filename": r.original_filename, "bytes": r.file_size_bytes, "sha256": r.sha256, "legal_ref": r.legal_ref,
            "received_by": r.received_by, "received_at": iso(r.received_at), "transport": r.transport,
            "parser": f"{r.parser_name} {r.parser_version}" if r.parser_name else None, "status": r.status,
            "attempt": r.attempt, "received": r.records_received, "parsed": r.records_parsed,
            "rejected": r.records_rejected, "error": r.error_detail, "started_at": iso(r.started_at),
            "completed_at": iso(r.completed_at), "deleted_at": iso(r.deleted_at), "deleted_by": r.deleted_by,
            "delete_reason": r.delete_reason}


@router.get("/batches")
def batches(request: Request, limit: int = Query(default=50, ge=1, le=500), include_deleted: bool = False,
            p: Principal = Depends(require(INGEST_MANAGE))):
    where = "" if include_deleted else "WHERE b.status <> 'deleted' "
    with request.app.state.engine.connect() as conn:
        rows = conn.execute(text(_BATCH_SQL + where + "ORDER BY b.created_at DESC, b.id LIMIT :n"), {"n": limit}).all()
    return [_batch(r) for r in rows]


def _one(conn, batch_id: uuid.UUID) -> dict:
    r = conn.execute(text(_BATCH_SQL + "WHERE b.id = :id"), {"id": batch_id}).first()
    if r is None:
        raise HTTPException(404, f"no batch {batch_id}")
    reasons = conn.execute(text("SELECT reason_code, count(*) AS n FROM ingest_rejects WHERE batch_id = :id "
                                "GROUP BY reason_code ORDER BY n DESC, reason_code"), {"id": batch_id}).all()
    flags = conn.execute(text(_FLAGS_SQL), {"id": batch_id}).all()
    return {**_batch(r), "reject_reasons": {x.reason_code: x.n for x in reasons},
            "identity_flags": {x.flag: x.n for x in flags}}


@router.get("/batches/{batch_id}")
def batch(batch_id: uuid.UUID, request: Request, p: Principal = Depends(require(INGEST_MANAGE))):
    with request.app.state.engine.connect() as conn:
        return _one(conn, batch_id)


@router.post("/batches/{batch_id}/retry")
async def retry(batch_id: uuid.UUID, request: Request, p: Principal = Depends(require(INGEST_MANAGE))):
    engine = request.app.state.engine
    with engine.connect() as conn:
        _one(conn, batch_id)                                    # 404 for an unknown batch
    try:
        proc = await run_in_threadpool(process_batch, engine, request.app.state.settings, batch_id, retry=True,
                                       actor=p.actor)
    except IngestError as exc:
        raise HTTPException(409, str(exc)) from None
    return {"batch_id": str(batch_id), **_result(proc)}


class DeleteBody(BaseModel):
    reason: str = Field(min_length=5, max_length=500)


@router.post("/batches/{batch_id}/delete")
async def delete(batch_id: uuid.UUID, body: DeleteBody, request: Request,
                 p: Principal = Depends(require(INGEST_MANAGE))):
    engine = request.app.state.engine
    with engine.connect() as conn:
        _one(conn, batch_id)                                    # 404 for an unknown batch
    try:
        return await run_in_threadpool(delete_batch, engine, request.app.state.settings, batch_id,
                                       reason=body.reason, actor=p.actor, client_ip=client_ip(request))
    except IngestError as exc:
        raise HTTPException(409, str(exc)) from None
