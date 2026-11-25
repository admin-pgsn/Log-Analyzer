"""Source-file endpoints: evidence metadata, custody, records and single-file retry.

Bearer token required; files of cases the caller cannot access are reported as 404.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Response, status
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cdr.api.routes.imports import processing_config
from app.cdr.core.config import Settings, get_settings
from app.cdr.db.session import get_db
from app.cdr.models import CdrRecord, SourceFile
from app.cdr.schemas.imports import (
    IntegrityCheckResponse,
    PreviewResponse,
    CdrRecordResponse,
    CustodyEventResponse,
    CustodyLogResponse,
    Page,
    ProcessRequest,
    SourceFileResponse,
)
from app.cdr.security.auth import CurrentPrincipal, Principal, ensure_visible
from app.cdr.services.custody_service import verify_chain
from app.cdr.services.evidence_service import LocalEvidenceStore, get_evidence_store
from app.cdr.services import evidence_withdrawal, import_queue
from app.cdr.services.import_service import PROCESSABLE, ImportNotFound, ProcessingConflict, process_source_file
from app.cdr.services.integrity_service import verify_source_file
from app.cdr.services.preview_service import preview_stored_file

router = APIRouter(prefix="/source-files", tags=["evidence"],
                   responses={401: {"description": "Missing or invalid bearer token"}})


def _get_source_file(session: Session, source_file_id: uuid.UUID,
                     principal: Principal) -> SourceFile:
    source_file = session.get(SourceFile, source_file_id)
    if source_file is None:
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": "Source file not found."})
    ensure_visible(principal, source_file.case_id, "Source file")
    return source_file


@router.get("/withdrawn/list", summary="Which of the given source files have been withdrawn (not required)")
def list_withdrawn(
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    ids: Annotated[str, Query(description="Comma-separated source file ids")] = "",
) -> list[dict]:
    wanted: list[uuid.UUID] = []
    for part in ids.split(",")[:200]:
        try:
            wanted.append(uuid.UUID(part.strip()))
        except ValueError:
            continue
    return [w for w in evidence_withdrawal.withdrawn_among(wanted) if principal.can_access(w["case_id"])]


@router.post("/{source_file_id}/withdraw", summary="Withdraw an imported item that is not required (kept as a record, left out of checks)")
def withdraw_source_file(
    source_file_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    body: Annotated[dict, Body()],
) -> dict:
    source_file = _get_source_file(session, source_file_id, principal)
    reason = str(body.get("reason") or "").strip()
    if len(reason) < 5:
        raise HTTPException(422, detail={"code": "REASON_REQUIRED", "message": "Give a reason of at least 5 characters."})
    evidence_withdrawal.withdraw(source_file_id, str(source_file.case_id), reason[:500], principal.subject)
    return {"source_file_id": str(source_file_id), "withdrawn": True}


@router.get("/{source_file_id}", response_model=SourceFileResponse,
            summary="Evidence metadata, processing status and counts for one source file")
def get_source_file(
    source_file_id: uuid.UUID, principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> SourceFileResponse:
    return SourceFileResponse.model_validate(_get_source_file(session, source_file_id, principal))


@router.get("/{source_file_id}/custody-events", response_model=CustodyLogResponse,
            summary="Chain of custody, with hash-chain verification")
def get_custody_events(
    source_file_id: uuid.UUID, principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> CustodyLogResponse:
    events = _get_source_file(session, source_file_id, principal).custody_events
    return CustodyLogResponse(
        source_file_id=source_file_id,
        chain_valid=verify_chain(events),
        events=[CustodyEventResponse.model_validate(e) for e in events],
    )


@router.get("/{source_file_id}/records", response_model=Page[CdrRecordResponse],
            summary="Normalized records with provenance and original source values")
def list_records(
    source_file_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> Page[CdrRecordResponse]:
    _get_source_file(session, source_file_id, principal)
    query = select(CdrRecord).where(CdrRecord.source_file_id == source_file_id)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(
        query.order_by(CdrRecord.source_row_number).limit(limit).offset(offset)
    ).all()
    return Page(items=[CdrRecordResponse.model_validate(r) for r in rows],
                total=total, limit=limit, offset=offset)


@router.post("/{source_file_id}/process", response_model=SourceFileResponse,
             summary="Process or retry one file (only if received or failed)",
             responses={409: {"description": "File already processed, or file/case busy"}})
def process_file(
    source_file_id: uuid.UUID,
    response: Response,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    store: Annotated[LocalEvidenceStore, Depends(get_evidence_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    body: Annotated[ProcessRequest | None, Body()] = None,
    background: Annotated[bool, Query(description="Queue the work and answer at once (202); poll GET /imports/{id}")] = False,
) -> SourceFileResponse:
    options, mapping, rules = processing_config(body)
    queued_file = _get_source_file(session, source_file_id, principal)
    if background:
        if queued_file.status not in PROCESSABLE:
            raise HTTPException(409, detail={"code": "NOT_PROCESSABLE", "message":
                                             f"File status is '{queued_file.status}'; only received or failed files can be processed."})
        import_queue.submit(queued_file.import_id, queued_file.case_id, [import_queue.Task(options, mapping, rules, source_file_id)], principal)
        response.status_code = status.HTTP_202_ACCEPTED
        return SourceFileResponse.model_validate(queued_file)
    try:
        source_file = process_source_file(session, store, settings, source_file_id,
                                          options, mapping, principal=principal, rules=rules)
    except ImportNotFound:
        raise HTTPException(404, detail={"code": "NOT_FOUND",
                                         "message": "Source file not found."}) from None
    except ProcessingConflict as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": exc.message}) from None
    return SourceFileResponse.model_validate(source_file)


@router.post("/{source_file_id}/preview", response_model=PreviewResponse,
             summary="Preview a preserved file with a (corrected) mapping; nothing is stored")
def preview_source_file(
    source_file_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    store: Annotated[LocalEvidenceStore, Depends(get_evidence_store)],
    body: Annotated[ProcessRequest | None, Body()] = None,
    max_rows: Annotated[int, Query(ge=1, le=200)] = 20,
) -> PreviewResponse:
    """Same parser, mapping, normalization and validation as processing, applied to the
    stored original (read-only), so the mapping of a failed file can be corrected and
    re-validated before `POST /source-files/{id}/process`. Duplicates are not checked."""
    source_file = _get_source_file(session, source_file_id, principal)  # 404 before anything else
    options, mapping, rules = processing_config(body)
    result = preview_stored_file(
        path=store.path_for(source_file.storage_key), file_name=source_file.original_filename,
        file_format=source_file.file_format, detected=source_file.detected_media_type,
        size=source_file.size_bytes, sha256=source_file.sha256, case_id=source_file.case_id,
        options=options, mapping=mapping, rules=rules,
        format_override=source_file.import_batch.format_override, max_rows=max_rows)
    return PreviewResponse.model_validate(result.__dict__)


@router.post("/{source_file_id}/verify-integrity", response_model=IntegrityCheckResponse,
             summary="Re-hash the preserved original and record the result in custody",
             responses={409: {"description": "File busy"}})
def verify_integrity(
    source_file_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    store: Annotated[LocalEvidenceStore, Depends(get_evidence_store)],
) -> IntegrityCheckResponse:
    _get_source_file(session, source_file_id, principal)
    try:
        result = verify_source_file(session, store, source_file_id, principal)
    except ImportNotFound:
        raise HTTPException(404, detail={"code": "NOT_FOUND",
                                         "message": "Source file not found."}) from None
    except ProcessingConflict as exc:
        raise HTTPException(409, detail={"code": exc.code, "message": exc.message}) from None
    return IntegrityCheckResponse(
        source_file_id=result.source_file_id, intact=result.intact,
        expected_sha256=result.expected_sha256, observed_sha256=result.observed_sha256,
        verified_at=result.verified_at, custody_sequence_number=result.custody_sequence_number,
    )
