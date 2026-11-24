"""Upload, processing and import-history endpoints.

Paths are unprefixed until the shared base path/versioning is agreed (#2).
Every endpoint requires a bearer token; access is limited to the caller's cases
(app.cdr.security.auth). Resources of other cases are reported as 404.
"""

import codecs
import csv
import io
import json
import uuid
from datetime import UTC, date, datetime, timedelta
from typing import Annotated

from fastapi import (
    APIRouter,
    Response,
    Body,
    Depends,
    File,
    Form,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from sqlalchemy import String, cast, false, func, or_, select
from sqlalchemy.orm import Session

from app.cdr.core.config import Settings, get_settings
from app.cdr.db.session import get_db
from pydantic import BaseModel
from pydantic import ValidationError as PydanticValidationError

from app.cdr.models import CdrRecord, DuplicateDetection, ImportBatch, ImportValidationError, SourceFile
from app.cdr.models.enums import ErrorSeverity, ImportBatchStatus
from app.cdr.parsers.base_parser import ParseOptions
from app.cdr.schemas.imports import (
    CdrRecordResponse,
    PreviewResponse,
    RecordDetailResponse,
    SourceReference,
    DuplicateResponse,
    ImportBatchResponse,
    ImportSummaryResponse,
    Page,
    ProcessRequest,
    SkippedFileResponse,
    ValidationIssueResponse,
)
from app.cdr.security.auth import CurrentPrincipal, Principal, ensure_visible, require_case
from app.cdr.services.evidence_service import LocalEvidenceStore, get_evidence_store
from app.cdr.services import import_queue
from app.cdr.services.import_service import PROCESSABLE, ImportNotFound, ProcessResult, process_import
from app.cdr.services.mapping_service import FieldMapping, MappingError
from app.cdr.services.preview_service import preview_file
from app.cdr.services.upload_service import (
    IncomingFile, UploadRejected, intake_files, validate_format_override,
)
from app.cdr.services.validation_service import RowRules

UPLOAD_PATH = "/imports"

AUTH_RESPONSES = {401: {"description": "Missing or invalid bearer token"},
                  503: {"description": "Authentication not configured"}}

router = APIRouter(tags=["imports"], responses=AUTH_RESPONSES)

Limit = Annotated[int, Query(ge=1, le=500)]
Offset = Annotated[int, Query(ge=0)]


def not_found(what: str) -> HTTPException:
    return HTTPException(404, detail={"code": "NOT_FOUND", "message": f"{what} not found."})


def processing_inputs(request: ProcessRequest | None) -> tuple[ParseOptions, FieldMapping]:
    """Backward-compatible: parse options and mapping only."""
    options, mapping, _ = processing_config(request)
    return options, mapping


def processing_config(request: ProcessRequest | None) -> tuple[ParseOptions, FieldMapping, RowRules]:
    request = request or ProcessRequest()
    if request.encoding is not None:
        try:
            codecs.lookup(request.encoding)
        except LookupError:
            raise HTTPException(422, detail={"code": "INVALID_ENCODING",
                                             "message": f"Unknown encoding '{request.encoding}'."})
    if request.csv_delimiter in ('"', "\r", "\n"):
        raise HTTPException(422, detail={"code": "INVALID_DELIMITER",
                                         "message": "Delimiter cannot be a quote or line break."})
    try:
        mapping = FieldMapping(request.field_mapping or {})
    except MappingError as exc:
        raise HTTPException(422, detail={"code": "INVALID_FIELD_MAPPING", "message": str(exc)})
    try:
        rules = RowRules(source_timezone=(request.source_timezone or "").strip() or None,
                         source_timezone_confirmed=request.source_timezone_confirmed,
                         date_from=request.date_from, date_to=request.date_to,
                         date_range_mode=request.date_range_mode,
                         required_fields=get_settings().required_fields,
                         date_order=request.date_order,
                         msisdn_rule_version=get_settings().cdr_active_msisdn_rule)
    except ValueError as exc:
        raise HTTPException(422, detail={"code": "INVALID_PROCESS_OPTIONS", "message": str(exc)})
    options = ParseOptions(encoding=request.encoding, csv_delimiter=request.csv_delimiter,
                           sheet_name=request.sheet_name,
                           asn1_profile=(request.asn1_profile or "").strip() or None,
                           header_row=request.header_row)
    return options, mapping, rules


def visible_imports(query, principal: Principal, case_id: str | None = None):
    """Restrict an ImportBatch query to the caller's cases (and optionally one case)."""
    if case_id is not None:
        query = query.where(ImportBatch.case_id == case_id)
        if not principal.can_access(case_id):
            query = query.where(false())
    elif not principal.all_cases:
        query = query.where(ImportBatch.case_id.in_(sorted(principal.case_ids)))
    return query


def filter_issues(query, source_file_id=None, severity=None, error_code=None, q=None):
    """Shared by the error list and the CSV export, so both return the same rows."""
    if source_file_id is not None:
        query = query.where(ImportValidationError.source_file_id == source_file_id)
    if severity is not None:
        query = query.where(ImportValidationError.severity == severity.value)
    if error_code:
        query = query.where(ImportValidationError.error_code == error_code)
    if q and q.strip():
        text = q.strip()
        like = "%" + text.replace("%", r"\%").replace("_", r"\_") + "%"
        conditions = [ImportValidationError.field_name.ilike(like), ImportValidationError.source_column.ilike(like),
                      ImportValidationError.source_value.ilike(like), ImportValidationError.message.ilike(like),
                      ImportValidationError.error_code.ilike(like)]
        if text.isdigit():
            conditions.append(ImportValidationError.source_row_number == int(text))
        query = query.where(or_(*conditions))
    return query


def get_visible_batch(session: Session, import_id: uuid.UUID, principal: Principal) -> ImportBatch:
    batch = session.get(ImportBatch, import_id)
    if batch is None:
        raise not_found("Import")
    ensure_visible(principal, batch.case_id, "Import")
    return batch


def _result_response(result: ProcessResult) -> ImportBatchResponse:
    response = ImportBatchResponse.model_validate(result.batch)
    response.skipped = [SkippedFileResponse(source_file_id=s.source_file_id, code=s.code,
                                            message=s.message) for s in result.skipped]
    return response


@router.post(
    UPLOAD_PATH,
    status_code=status.HTTP_201_CREATED,
    response_model=ImportBatchResponse,
    summary="Upload one or more CDR files for a case",
    responses={
        403: {"description": "No access to the case"},
        411: {"description": "Content-Length missing"},
        413: {"description": "Request or file too large"},
        415: {"description": "Unsupported file type or content does not match extension"},
        422: {"description": "Invalid case_id, filename, empty file or too many files"},
    },
)
def upload_files(
    request: Request,
    principal: CurrentPrincipal,
    case_id: Annotated[str, Form(description="Case the files belong to")],
    files: Annotated[list[UploadFile], File(description="One or more CDR files")],
    session: Annotated[Session, Depends(get_db)],
    store: Annotated[LocalEvidenceStore, Depends(get_evidence_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    process: Annotated[bool, Form(description="Process immediately with default options")] = False,
    operator: Annotated[str | None, Form(description="Declared source operator (free text)")] = None,
    file_format: Annotated[str | None, Form(alias="format", description="auto (default) or csv/xls/xlsx/xml; content is still checked")] = None,
    file_operators: Annotated[list[str] | None, Form(description="Per-file operator, one entry per file in upload order (empty = use operator)")] = None,
) -> ImportBatchResponse:
    """Preserves each original file unchanged, records its SHA-256 and metadata, and
    writes the initial custody events (all files or none). With `process=true` the
    files are then processed with default options; evidence intake is committed first
    and is not undone if processing fails."""
    require_case(principal, case_id)
    incoming = [IncomingFile(f.filename or "", f.content_type, f.file) for f in files]
    try:
        batch = intake_files(
            session=session, store=store, settings=settings, case_id=case_id, files=incoming,
            client_address=request.client.host if request.client else None,
            principal=principal, operator=operator, format_override=file_format,
            file_operators=file_operators,
        )
    except UploadRejected as exc:
        raise HTTPException(exc.status_code, detail=exc.as_detail()) from exc
    if process:
        options, mapping, rules = processing_config(None)
        return _result_response(
            process_import(session, store, settings, batch.id, options, mapping, principal, rules))
    return ImportBatchResponse.model_validate(batch)


@router.get("/imports", response_model=Page[ImportSummaryResponse],
            summary="Import history (only cases the caller may access)")
def list_imports(
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    case_id: str | None = None,
    status_filter: Annotated[ImportBatchStatus | None, Query(alias="status")] = None,
    operator: str | None = None,
    created_from: Annotated[date | None, Query(description="Inclusive, UTC date")] = None,
    created_to: Annotated[date | None, Query(description="Inclusive, UTC date")] = None,
    q: Annotated[str | None, Query(max_length=100, description="Import ID prefix or case text")] = None,
    limit: Limit = 50,
    offset: Offset = 0,
) -> Page[ImportSummaryResponse]:
    query = visible_imports(select(ImportBatch), principal, case_id)
    if created_from is not None:
        query = query.where(ImportBatch.created_at >= datetime.combine(created_from, datetime.min.time(), UTC))
    if created_to is not None:
        query = query.where(ImportBatch.created_at < datetime.combine(created_to + timedelta(days=1), datetime.min.time(), UTC))
    if q and q.strip():
        term = q.strip().lower().replace("%", r"\%").replace("_", r"\_")
        query = query.where(or_(cast(ImportBatch.id, String).ilike(f"{term}%"),
                                ImportBatch.case_id.ilike(f"%{term}%")))
    if status_filter is not None:
        query = query.where(ImportBatch.status == status_filter.value)
    if operator is not None:  # import-level or any file's operator (multi-operator uploads)
        query = query.where((ImportBatch.operator == operator) | select(SourceFile.id).where(
            SourceFile.import_id == ImportBatch.id, SourceFile.declared_operator == operator).exists())
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(
        query.order_by(ImportBatch.created_at.desc(), ImportBatch.id).limit(limit).offset(offset)
    ).all()
    return Page(items=[ImportSummaryResponse.model_validate(r) for r in rows],
                total=total, limit=limit, offset=offset)


@router.get("/imports/{import_id}", response_model=ImportBatchResponse,
            summary="Import summary with per-file status and counts")
def get_import(
    import_id: uuid.UUID, principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> ImportBatchResponse:
    response = ImportBatchResponse.model_validate(get_visible_batch(session, import_id, principal))
    response.background_job = import_queue.state(import_id)
    return response


@router.post("/imports/{import_id}/process", response_model=ImportBatchResponse,
             summary="Process (or retry) all received/failed files of an import")
def process_import_endpoint(
    import_id: uuid.UUID,
    response: Response,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    store: Annotated[LocalEvidenceStore, Depends(get_evidence_store)],
    settings: Annotated[Settings, Depends(get_settings)],
    body: Annotated[ProcessRequest | None, Body()] = None,
    background: Annotated[bool, Query(description="Queue the work and answer at once (202); poll GET /imports/{id}")] = False,
) -> ImportBatchResponse:
    """Safe to call repeatedly and concurrently: completed files are never re-imported,
    failed files are retried, and files that are busy (locked by another request) are
    listed in `skipped` with a reason."""
    options, mapping, rules = processing_config(body)
    batch = get_visible_batch(session, import_id, principal)
    if background:
        if any(f.status in PROCESSABLE for f in batch.source_files):
            import_queue.submit(import_id, batch.case_id, [import_queue.Task(options, mapping, rules)], principal)
            response.status_code = status.HTTP_202_ACCEPTED
        answer = ImportBatchResponse.model_validate(batch)
        answer.background_job = import_queue.state(import_id)
        return answer
    try:
        result = process_import(session, store, settings, import_id, options, mapping,
                                principal, rules)
    except ImportNotFound:
        raise not_found("Import") from None
    return _result_response(result)


@router.get("/imports/{import_id}/errors", response_model=Page[ValidationIssueResponse],
            summary="Row- and file-level validation findings")
def list_errors(
    import_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    source_file_id: uuid.UUID | None = None,
    severity: ErrorSeverity | None = None,
    error_code: str | None = None,
    q: Annotated[str | None, Query(max_length=200, description="Row number, field, column, value or reason")] = None,
    limit: Limit = 100,
    offset: Offset = 0,
) -> Page[ValidationIssueResponse]:
    get_visible_batch(session, import_id, principal)
    query = filter_issues(select(ImportValidationError).where(ImportValidationError.import_id == import_id),
                          source_file_id, severity, error_code, q)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(query.order_by(
        ImportValidationError.source_file_id,
        ImportValidationError.source_row_number.asc().nulls_first(),
        ImportValidationError.created_at, ImportValidationError.id,
    ).limit(limit).offset(offset)).all()
    return Page(items=[ValidationIssueResponse.model_validate(r) for r in rows],
                total=total, limit=limit, offset=offset)


@router.get("/imports/{import_id}/duplicates", response_model=Page[DuplicateResponse],
            summary="Duplicate files and records detected in an import")
def list_duplicates(
    import_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    limit: Limit = 100,
    offset: Offset = 0,
) -> Page[DuplicateResponse]:
    get_visible_batch(session, import_id, principal)
    query = select(DuplicateDetection).where(DuplicateDetection.import_id == import_id)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(query.order_by(
        DuplicateDetection.source_file_id,
        DuplicateDetection.source_row_number.asc().nulls_first(), DuplicateDetection.id,
    ).limit(limit).offset(offset)).all()
    return Page(items=[DuplicateResponse.model_validate(r) for r in rows],
                total=total, limit=limit, offset=offset)


@router.get("/imports/{import_id}/records", response_model=Page[CdrRecordResponse],
            summary="Normalized records of an import (all files, or one file)")
def list_import_records(
    import_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    source_file_id: uuid.UUID | None = None,
    limit: Limit = 100,
    offset: Offset = 0,
) -> Page[CdrRecordResponse]:
    get_visible_batch(session, import_id, principal)
    query = select(CdrRecord).where(CdrRecord.import_id == import_id)
    if source_file_id is not None:
        query = query.where(CdrRecord.source_file_id == source_file_id)
    total = session.scalar(select(func.count()).select_from(query.subquery()))
    rows = session.scalars(query.order_by(
        CdrRecord.source_file_id, CdrRecord.source_row_number).limit(limit).offset(offset)).all()
    return Page(items=[CdrRecordResponse.model_validate(r) for r in rows],
                total=total, limit=limit, offset=offset)


PREVIEW_PATH = "/imports/preview"
EXPORT_COLUMNS = ("source_file", "source_row_number", "severity", "error_code", "field_name",
                  "source_column", "source_value", "message", "source_file_id", "cdr_record_id")


@router.post(PREVIEW_PATH, response_model=PreviewResponse,
             summary="Preview and validate a candidate file (nothing is stored)",
             responses={403: {"description": "No access to the case"},
                        413: {"description": "File too large"},
                        415: {"description": "Unsupported type or content mismatch"}})
def preview_import_file(
    principal: CurrentPrincipal,
    settings: Annotated[Settings, Depends(get_settings)],
    case_id: Annotated[str, Form()],
    file: Annotated[UploadFile, File(description="One CDR file to preview")],
    file_format: Annotated[str | None, Form(alias="format")] = None,
    options: Annotated[str | None, Form(description="JSON ProcessRequest (mapping, timezone, ...)")] = None,
    max_rows: Annotated[int, Form(ge=1, le=200)] = 20,
) -> PreviewResponse:
    """Parses the first rows with the same parser, mapping, normalization and validation
    as processing. The file is held in a temporary file only; no evidence or database
    records are created. Duplicate detection is not included."""
    require_case(principal, case_id)
    try:
        request = ProcessRequest.model_validate(json.loads(options)) if options else None
    except (json.JSONDecodeError, PydanticValidationError) as exc:
        raise HTTPException(422, detail={"code": "INVALID_PROCESS_OPTIONS", "message": str(exc)}) from exc
    parse_options, mapping, rules = processing_config(request)
    try:
        override = validate_format_override(file_format, settings)
        result = preview_file(file=IncomingFile(file.filename or "", file.content_type, file.file),
                              case_id=case_id, settings=settings, options=parse_options,
                              mapping=mapping, rules=rules, format_override=override,
                              max_rows=max_rows)
    except UploadRejected as exc:
        raise HTTPException(exc.status_code, detail=exc.as_detail()) from exc
    return PreviewResponse.model_validate(result.__dict__)


def _csv_safe(value: object) -> str:
    """Neutralise spreadsheet formula injection in exported text."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


@router.get("/imports/{import_id}/errors/export",
            summary="Download validation findings as CSV",
            response_class=Response,
            responses={200: {"content": {"text/csv": {}}}})
def export_errors(
    import_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
    source_file_id: uuid.UUID | None = None,
    severity: ErrorSeverity | None = None,
    error_code: str | None = None,
    q: Annotated[str | None, Query(max_length=200)] = None,
) -> Response:
    get_visible_batch(session, import_id, principal)
    query = (select(ImportValidationError, SourceFile.original_filename)
             .join(SourceFile, SourceFile.id == ImportValidationError.source_file_id)
             .where(ImportValidationError.import_id == import_id))
    query = filter_issues(query, source_file_id, severity, error_code, q)
    query = query.order_by(SourceFile.received_at, ImportValidationError.source_row_number.asc().nulls_first(),
                           ImportValidationError.created_at, ImportValidationError.id)
    buffer = io.StringIO()
    writer = csv.writer(buffer, lineterminator="\r\n")
    writer.writerow(EXPORT_COLUMNS)
    for issue, filename in session.execute(query):
        writer.writerow([_csv_safe(v) for v in (
            filename, issue.source_row_number, issue.severity, issue.error_code, issue.field_name,
            issue.source_column, issue.source_value, issue.message, issue.source_file_id,
            issue.cdr_record_id)])
    return Response(content="\ufeff" + buffer.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             f'attachment; filename="validation-errors-{import_id}.csv"'})


@router.get("/records/{record_id}", response_model=RecordDetailResponse,
            summary="One normalized record with its source reference and findings")
def get_record(
    record_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> RecordDetailResponse:
    record = session.get(CdrRecord, record_id)
    if record is None:
        raise not_found("Record")
    ensure_visible(principal, record.case_id, "Record")
    source = session.get(SourceFile, record.source_file_id)
    issues = session.scalars(
        select(ImportValidationError).where(ImportValidationError.cdr_record_id == record_id)
        .order_by(ImportValidationError.created_at, ImportValidationError.id)).all()
    return RecordDetailResponse(
        record=CdrRecordResponse.model_validate(record),
        source_reference=SourceReference(
            source_file_id=source.id, import_id=source.import_id,
            original_filename=source.original_filename, file_format=source.file_format,
            sha256=source.sha256, source_row_number=record.source_row_number,
            row_number_definition=(source.parse_options or {}).get("row_number_definition")),
        issues=[ValidationIssueResponse.model_validate(i) for i in issues],
    )


class ErrorCodeCount(BaseModel):
    error_code: str
    severity: str
    count: int


class ErrorSummaryResponse(BaseModel):
    total: int
    errors: int
    warnings: int
    rejected_rows: int  # distinct (file, row) pairs with at least one error
    by_code: list[ErrorCodeCount]


@router.get("/imports/{import_id}/errors/summary", response_model=ErrorSummaryResponse,
            summary="Finding counts per code and severity (for filters)")
def error_summary(
    import_id: uuid.UUID,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> ErrorSummaryResponse:
    get_visible_batch(session, import_id, principal)
    issue = ImportValidationError
    rows = session.execute(
        select(issue.error_code, issue.severity, func.count())
        .where(issue.import_id == import_id).group_by(issue.error_code, issue.severity)
        .order_by(func.count().desc(), issue.error_code)).all()
    rejected = session.scalar(
        select(func.count()).select_from(
            select(issue.source_file_id, issue.source_row_number)
            .where(issue.import_id == import_id, issue.severity == "error", issue.source_row_number.is_not(None))
            .distinct().subquery()))
    by_code = [ErrorCodeCount(error_code=c, severity=s, count=n) for c, s, n in rows]
    return ErrorSummaryResponse(
        total=sum(c.count for c in by_code),
        errors=sum(c.count for c in by_code if c.severity == "error"),
        warnings=sum(c.count for c in by_code if c.severity == "warning"),
        rejected_rows=rejected, by_code=by_code)


@router.get("/meta/import-operators", response_model=list[str], tags=["meta"],
            summary="Operators used by the caller's imports (history filter)")
def import_operators(
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> list[str]:
    batch_ops = visible_imports(select(ImportBatch.operator).where(ImportBatch.operator.is_not(None)), principal)
    file_ops = visible_imports(
        select(SourceFile.declared_operator).join(ImportBatch, ImportBatch.id == SourceFile.import_id)
        .where(SourceFile.declared_operator.is_not(None)), principal)
    return sorted(set(session.scalars(batch_ops)) | set(session.scalars(file_ops)))
