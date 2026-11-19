"""CDR processing pipeline: parse → map → validate → normalize → detect duplicates →
persist, with per-file status, counts, custody events and batch summaries.

Transaction model (per file):
- The source_files row is locked (FOR UPDATE NOWAIT) and processed in ONE transaction,
  so a crash or concurrent attempt can never leave partial records behind.
- Rows go into a SAVEPOINT. A file-level failure (unreadable or malformed file) rolls
  back that file's rows, then records `failed` status, the error and custody events.
- Only files in `received` or `failed` status are processed. That makes retry safe:
  completed files are never re-imported, and failed files have no rows to clean up.
- Files of the SAME CASE are processed one at a time: each file transaction first takes
  a transaction-scoped advisory lock on the case (waiting up to
  PROCESSING_LOCK_TIMEOUT_SECONDS, else CASE_BUSY). Duplicate detection therefore sees
  every record committed by earlier files, even with concurrent requests or workers.
- Independently of that lock, record_identities (PRIMARY KEY case_id, record_fingerprint)
  guarantees at database level that one logical record is stored once per case.
"""

import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from psycopg.errors import LockNotAvailable
from sqlalchemy import func, insert, select, text
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.cdr.core.config import Settings
from app.cdr.db.session import APPLICATION_NAME
from app.cdr.models import (
    CdrRecord,
    CustodyEvent,
    DuplicateDetection,
    ImportBatch,
    ImportValidationError,
    SourceFile,
)
from app.cdr.models.enums import (
    ActorType,
    CustodyEventType,
    DuplicateAction,
    ImportBatchStatus,
    SourceFileStatus,
)
from app.cdr.parsers import get_parser
from app.cdr.parsers.base_parser import ParsedRow, ParseError, ParseOptions, is_blank
from app.cdr.security.auth import Principal
from app.cdr.services.custody_service import CustodyChain
from app.cdr.services.duplicate_service import (
    FINGERPRINT_FIELDS,
    FINGERPRINT_VERSION,
    claim_identities,
    stored_identities,
)
from app.cdr.services.evidence_service import LocalEvidenceStore
from app.cdr.models.cdr_record import CONTRACT_FIELDS
from app.cdr.services.mapping_service import FieldMapping, sample_rows
from app.cdr.services.normalization_service import NORMALIZED_FIELDS

# Developer 1 derived columns written with every record (see normalization_service).
DERIVED_FIELDS = ("timestamp_utc", "timestamp_utc_offset_minutes", "timestamp_tz_source",
                  "timestamp_timezone", "call_direction", "service_type", "date_range_status",
                  "network_generation", "a_party_canonical", "b_party_canonical",
                  "msisdn_rule_version")
from app.cdr.services.validation_service import RowResult, RowRules, validate_row

logger = logging.getLogger(__name__)

CHUNK_SIZE = 500
IDENTITY_FK = "fk_record_identities_cdr_record_id_cdr_records"
PROCESSABLE = {SourceFileStatus.RECEIVED.value, SourceFileStatus.FAILED.value}
TERMINAL = {SourceFileStatus.COMPLETED.value, SourceFileStatus.COMPLETED_WITH_ERRORS.value,
            SourceFileStatus.FAILED.value, SourceFileStatus.REJECTED.value}


class ImportNotFound(Exception):
    pass


@dataclass
class SkippedFile:
    source_file_id: uuid.UUID
    code: str
    message: str


@dataclass
class ProcessResult:
    batch: ImportBatch
    skipped: list[SkippedFile]


class ProcessingConflict(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class _Counts:
    total: int = 0
    accepted: int = 0
    rejected: int = 0
    duplicates: int = 0
    blank: int = 0
    warnings: int = 0
    unmapped: set[str] = field(default_factory=set)
    mapped_fields: set[str] = field(default_factory=set)


SYSTEM_ASSIGNED_FIELDS = frozenset({"case_id", "import_id", "source_file"})


def _sanitize(value: str | None) -> str | None:
    return value.replace("\x00", "\\x00") if value is not None else None


# --- public API ----------------------------------------------------------------------

def process_import(session: Session, store: LocalEvidenceStore, settings: Settings,
                   import_id: uuid.UUID, options: ParseOptions, mapping: FieldMapping,
                   principal: Principal | None = None,
                   rules: RowRules | None = None) -> ProcessResult:
    """Process every `received`/`failed` file of an import, then refresh its summary."""
    batch = session.get(ImportBatch, import_id)
    if batch is None:
        raise ImportNotFound
    file_ids = [f.id for f in batch.source_files if f.status in PROCESSABLE]
    skipped: list[SkippedFile] = []
    for file_id in file_ids:
        try:
            process_source_file(session, store, settings, file_id, options, mapping,
                                refresh_batch=False, principal=principal, rules=rules)
        except ProcessingConflict as exc:
            logger.info("Skipping file %s: %s", file_id, exc.message)
            skipped.append(SkippedFile(file_id, exc.code, exc.message))
    refresh_batch_summary(session, import_id)
    session.commit()
    session.refresh(batch)
    return ProcessResult(batch, skipped)


def process_source_file(session: Session, store: LocalEvidenceStore, settings: Settings,
                        source_file_id: uuid.UUID, options: ParseOptions, mapping: FieldMapping,
                        *, refresh_batch: bool = True,
                        principal: Principal | None = None,
                        rules: RowRules | None = None) -> SourceFile:
    try:
        return _process_locked(session, store, settings, source_file_id, options, mapping,
                               refresh_batch, principal, rules or RowRules())
    except BaseException:
        session.rollback()
        raise


def refresh_batch_summary(session: Session, import_id: uuid.UUID) -> ImportBatch:
    session.flush()
    batch = session.get(ImportBatch, import_id)
    files = session.scalars(select(SourceFile).where(SourceFile.import_id == import_id)
                            .execution_options(populate_existing=True)).all()
    statuses = [f.status for f in files]
    batch.total_rows = sum(f.total_rows for f in files)
    batch.accepted_rows = sum(f.accepted_rows for f in files)
    batch.rejected_rows = sum(f.rejected_rows for f in files)
    batch.duplicate_rows = sum(f.duplicate_rows for f in files)
    started = [f.processing_started_at for f in files if f.processing_started_at]
    if started and batch.started_at is None:
        batch.started_at = min(started)

    if all(s == SourceFileStatus.RECEIVED.value for s in statuses):
        batch.status = ImportBatchStatus.PENDING.value
    elif any(s not in TERMINAL for s in statuses):
        batch.status = ImportBatchStatus.PROCESSING.value
    elif all(s == SourceFileStatus.FAILED.value for s in statuses):
        batch.status = ImportBatchStatus.FAILED.value
    elif any(s in (SourceFileStatus.FAILED.value, SourceFileStatus.COMPLETED_WITH_ERRORS.value)
             for s in statuses):
        batch.status = ImportBatchStatus.COMPLETED_WITH_ERRORS.value
    else:
        batch.status = ImportBatchStatus.COMPLETED.value

    finished = [f.processing_completed_at for f in files if f.processing_completed_at]
    if all(s in TERMINAL for s in statuses) and finished:
        batch.completed_at = max(finished)
    else:
        batch.completed_at = None
    return batch


# --- per-file processing ---------------------------------------------------------------

def _acquire_case_lock(session: Session, case_id: str, timeout_seconds: int) -> None:
    """Serialize processing per case for the rest of this transaction."""
    previous = session.scalar(text("SELECT current_setting('lock_timeout')"))
    try:
        session.execute(text("SELECT set_config('lock_timeout', :t, true)"),
                        {"t": f"{timeout_seconds}s"})
        session.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:k, 0))"),
                        {"k": f"cdr_import:case:{case_id}"})
        session.execute(text("SELECT set_config('lock_timeout', :t, true)"), {"t": previous})
    except OperationalError as exc:
        if isinstance(exc.orig, LockNotAvailable):
            session.rollback()
            raise ProcessingConflict(
                "CASE_BUSY", "Another file of this case is being processed; try again later."
            ) from exc
        raise


def _lock_file(session: Session, source_file_id: uuid.UUID) -> SourceFile:
    try:
        source_file = session.scalars(
            select(SourceFile).where(SourceFile.id == source_file_id)
            .with_for_update(nowait=True).execution_options(populate_existing=True)
        ).one_or_none()
    except OperationalError as exc:
        if isinstance(exc.orig, LockNotAvailable):
            session.rollback()
            raise ProcessingConflict("FILE_BUSY", "The file is being processed.") from exc
        raise
    if source_file is None:
        raise ImportNotFound
    if source_file.status not in PROCESSABLE:
        session.rollback()
        raise ProcessingConflict(
            "NOT_PROCESSABLE",
            f"File status is '{source_file.status}'; only received or failed files can be processed.",
        )
    return source_file


def _process_locked(session, store, settings, source_file_id, options, mapping, refresh_batch,
                    principal, rules: RowRules):
    case_id = session.scalar(select(SourceFile.case_id).where(SourceFile.id == source_file_id))
    if case_id is None:
        raise ImportNotFound
    _acquire_case_lock(session, case_id, settings.processing_lock_timeout_seconds)
    source_file = _lock_file(session, source_file_id)
    parser = get_parser(source_file.file_format)
    # Targets not given explicitly are auto-mapped with the SAME rules and sample size as the
    # mapping screen's preview (direct API parity); explicit choices and nulls always win.
    sample_columns, sample = sample_rows(parser.parse(store.path_for(source_file.storage_key), options))
    mapping, auto_mapped = mapping.complete(sample_columns, sample)
    previous = session.scalars(
        select(CustodyEvent).where(CustodyEvent.source_file_id == source_file.id)
        .order_by(CustodyEvent.sequence_number.desc()).limit(1)
    ).first()
    attempt = 1 + session.scalar(
        select(func.count()).select_from(CustodyEvent).where(
            CustodyEvent.source_file_id == source_file.id,
            CustodyEvent.event_type == CustodyEventType.PROCESSING_STARTED.value,
        )
    )
    chain = CustodyChain(source_file_id=source_file.id, case_id=source_file.case_id,
                         import_id=source_file.import_id, actor_type=ActorType.SYSTEM,
                         actor_id=APPLICATION_NAME, previous=previous)

    started_at = datetime.now(UTC)
    source_file.status = SourceFileStatus.PROCESSING.value
    source_file.processing_started_at = started_at
    source_file.processing_completed_at = None
    source_file.error_code = source_file.error_message = None
    source_file.total_rows = source_file.accepted_rows = 0
    source_file.rejected_rows = source_file.duplicate_rows = 0
    source_file.source_timezone = rules.source_timezone
    batch = source_file.import_batch
    batch.source_timezone = rules.source_timezone
    batch.date_from, batch.date_to = rules.date_from, rules.date_to
    batch.date_range_mode = rules.date_range_mode if rules.has_date_range else None
    tz_confirmation = timezone_confirmation(rules, principal, started_at)
    parse_options = {
        "attempt": attempt,
        "parser": {"name": parser.name, "version": parser.version},
        "row_number_definition": parser.row_number_definition,
        "encoding": options.encoding,
        "csv_delimiter": options.csv_delimiter if source_file.file_format == "csv" else None,
        "sheet_name": options.sheet_name,
        "header_row": options.header_row,
        **_parser_provenance(parser, options),
        "field_mapping": mapping.as_dict(),
        "auto_mapped": auto_mapped,
        "explicitly_unmapped": mapping.unmapped_fields,
        "file_format": source_file.file_format,
        "format_override": source_file.import_batch.format_override,
        **rules.as_dict(),
        "timezone_confirmation": tz_confirmation,
        "msisdn_rule": rules.msisdn_rule_version,
        "duplicate_rule": {"version": FINGERPRINT_VERSION, "fields": list(FINGERPRINT_FIELDS),
                           "scope": "case", "action": settings.duplicate_record_action},
    }
    source_file.parse_options = parse_options
    chain.append(CustodyEventType.PROCESSING_STARTED, occurred_at=started_at,
                 details={"attempt": attempt, "parser": parser.name,
                          "requested_by": principal.subject if principal else None,
                          "timezone_confirmation": tz_confirmation})

    # 1. Integrity: the preserved file must still match its intake hash.
    try:
        observed = store.sha256_of(source_file.storage_key)
    except OSError:
        observed = None
    if observed != source_file.sha256:
        chain.append(CustodyEventType.INTEGRITY_FAILED, sha256_observed=observed,
                     details={"expected_sha256": source_file.sha256,
                              "reason": "missing" if observed is None else "hash mismatch"})
        _finish_failed(session, source_file, chain, "INTEGRITY_FAILED",
                       "The stored file no longer matches its intake SHA-256.")
        return _commit(session, source_file, refresh_batch)
    chain.append(CustodyEventType.INTEGRITY_VERIFIED, sha256_observed=observed,
                 details={"algorithm": "sha256"})

    # Required fields (REQUIRED_CDR_FIELDS) must be mapped: same rule as the mapping screen,
    # so a direct API import cannot bypass it. The file fails (retryable with a mapping).
    if rules.required_fields and sample_columns:
        resolved, _ = mapping.resolve(sample_columns)
        missing = [f for f in rules.required_fields if f not in resolved]
        if missing:
            _finish_failed(session, source_file, chain, "REQUIRED_FIELDS_NOT_MAPPED",
                           f"Required field(s) not mapped: {', '.join(missing)}.")
            return _commit(session, source_file, refresh_batch)

    # 2. File-level duplicate (same SHA-256 earlier in the same case): flagged only.
    _flag_duplicate_file(session, source_file)

    # 3. Rows, inside a savepoint so a file-level failure leaves no partial data.
    counts = _Counts()
    savepoint = session.begin_nested()
    try:
        _import_rows(session, store, settings, source_file, parser, options, mapping, counts,
                     rules)
        savepoint.commit()
    except ParseError as exc:
        savepoint.rollback()
        where = f" (row {exc.row_number})" if exc.row_number else ""
        _finish_failed(session, source_file, chain, exc.code, exc.message + where)
        return _commit(session, source_file, refresh_batch)

    completed_at = datetime.now(UTC)
    source_file.total_rows = counts.total
    source_file.accepted_rows = counts.accepted
    source_file.rejected_rows = counts.rejected
    source_file.duplicate_rows = counts.duplicates
    source_file.status = (SourceFileStatus.COMPLETED_WITH_ERRORS.value if counts.rejected
                          else SourceFileStatus.COMPLETED.value)
    source_file.processing_completed_at = completed_at
    source_file.parse_options = {
        **parse_options,
        "blank_rows_skipped": counts.blank,
        "unmapped_source_columns": sorted(counts.unmapped),
        "contract_fields_found": sorted(counts.mapped_fields),
        "warnings": counts.warnings,
    }
    chain.append(CustodyEventType.PROCESSING_COMPLETED, occurred_at=completed_at, details={
        "status": source_file.status, "total_rows": counts.total,
        "accepted_rows": counts.accepted, "rejected_rows": counts.rejected,
        "duplicate_rows": counts.duplicates, "warnings": counts.warnings,
    })
    session.add_all(chain.events)
    return _commit(session, source_file, refresh_batch)


def timezone_confirmation(rules: RowRules, principal: Principal | None,
                          at: datetime) -> dict | None:
    """Provenance of the analyst's source-timezone confirmation (OPEN-06), or None.

    Recorded in `parse_options` and in the PROCESSING_STARTED custody event (inside the
    hash chain). An unconfirmed zone is never applied, so it produces no confirmation."""
    if not (rules.source_timezone and rules.source_timezone_confirmed):
        return None
    return {"source_timezone": rules.source_timezone, "confirmed": True,
            "confirmed_by": principal.subject if principal else None,
            "confirmed_at": at.astimezone(UTC).isoformat(timespec="microseconds"),
            "applies_to": "timestamps without a UTC offset"}


def naive_timestamp_without_zone(result: RowResult, rules: RowRules) -> bool:
    """A row has a local timestamp (no offset) and no confirmed zone to convert it."""
    return (rules.zone is None and result.normalized.get("timestamp") is not None
            and result.normalized.get("timestamp_tz_source") is None)


def _parser_provenance(parser, options: ParseOptions) -> dict:
    """Format-specific provenance (e.g. ASN.1 profile and module hashes). Configuration
    errors surface later as a file-level ParseError, not here."""
    describe = getattr(parser, "provenance", None)
    if describe is None:
        return {}
    try:
        return {"format_provenance": describe(options)}
    except ParseError:
        return {}


def _commit(session: Session, source_file: SourceFile, refresh_batch: bool) -> SourceFile:
    if refresh_batch:
        refresh_batch_summary(session, source_file.import_id)
    session.commit()
    return source_file


def _finish_failed(session, source_file, chain, code, message) -> None:
    now = datetime.now(UTC)
    source_file.status = SourceFileStatus.FAILED.value
    source_file.error_code = code
    source_file.error_message = message[:2000]
    source_file.processing_completed_at = now
    source_file.total_rows = source_file.accepted_rows = 0
    source_file.rejected_rows = source_file.duplicate_rows = 0
    chain.append(CustodyEventType.PROCESSING_FAILED, occurred_at=now,
                 details={"error_code": code, "message": source_file.error_message})
    session.add_all(chain.events)


def _flag_duplicate_file(session: Session, source_file: SourceFile) -> None:
    if source_file.duplicate_of_file_id is not None:
        return
    earlier = session.scalars(
        select(SourceFile).where(
            SourceFile.case_id == source_file.case_id,
            SourceFile.sha256 == source_file.sha256,
            SourceFile.id != source_file.id,
            (SourceFile.received_at < source_file.received_at)
            | ((SourceFile.received_at == source_file.received_at)
               & (SourceFile.id < source_file.id)),
        ).order_by(SourceFile.received_at, SourceFile.id).limit(1)
    ).first()
    if earlier is None:
        return
    source_file.duplicate_of_file_id = earlier.id
    session.add(DuplicateDetection(
        case_id=source_file.case_id, import_id=source_file.import_id,
        source_file_id=source_file.id, duplicate_type="file",
        matched_source_file_id=earlier.id, match_basis="sha256",
        match_value=source_file.sha256, action_taken=DuplicateAction.FLAGGED.value,
    ))


def _import_rows(session, store, settings, source_file, parser, options, mapping, counts,
                 rules: RowRules):
    path = store.path_for(source_file.storage_key)
    seen: dict[str, uuid.UUID] = {}
    chunk: list[RowResult] = []
    for row in _guarded(parser.parse(path, options)):
        if is_blank(row.values) and not row.issues:
            counts.blank += 1
            continue
        result = validate_row(row, mapping, source_file.case_id, rules)
        counts.total += 1
        counts.unmapped |= result.unmapped_columns
        counts.mapped_fields |= result.mapped_fields
        if naive_timestamp_without_zone(result, rules):
            # OPEN-06: never guessed, never left silently empty. The savepoint is rolled
            # back and the file fails (retryable with a confirmed IANA zone).
            raise ParseError(
                "SOURCE_TIMEZONE_REQUIRED",
                "A timestamp has no UTC offset and no source timezone was confirmed for this "
                "import. Select and confirm the IANA timezone (e.g. Asia/Kolkata for India) and retry.",
                row.row_number)
        chunk.append(result)
        if len(chunk) >= CHUNK_SIZE:
            _write_chunk(session, settings, source_file, chunk, seen, counts)
            chunk = []
    _write_chunk(session, settings, source_file, chunk, seen, counts)

    if counts.total and not counts.mapped_fields:
        raise ParseError("NO_MAPPED_FIELDS",
                         "No source column matches a contract field; provide a field mapping.")
    warnings = [
        _error_row(source_file, None, "UNMAPPED_COLUMN", "warning",
                   "Source column is not mapped to a contract field; its values are kept in "
                   "source_values only.", source_column=column)
        for column in sorted(counts.unmapped)
    ]
    if counts.total == 0:
        warnings.append(_error_row(source_file, None, "NO_DATA_ROWS", "warning",
                                   "The file contains no data rows."))
    missing = [f for f in CONTRACT_FIELDS
               if f not in SYSTEM_ASSIGNED_FIELDS and f not in counts.mapped_fields]
    if counts.total and missing:
        warnings.append(_error_row(
            source_file, None, "CONTRACT_FIELDS_NOT_IN_SOURCE", "warning",
            "No source column for: " + ", ".join(missing) + ". These fields are stored as empty "
            "(unknown), never inferred.", source_value=", ".join(missing)))
    if warnings:
        session.execute(insert(ImportValidationError), warnings)


def _guarded(rows: Iterator[ParsedRow]) -> Iterator[ParsedRow]:
    """Turn unexpected parser-library exceptions (corrupt files) into ParseError.
    Only parsing runs inside the iterator, so database errors are never masked."""
    while True:
        try:
            row = next(rows)
        except StopIteration:
            return
        except ParseError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("Parser failure: %s", exc.__class__.__name__)
            raise ParseError("UNREADABLE_FILE", f"The file could not be read: {exc}") from exc
        yield row


def _error_row(source_file, row_number, code, severity, message, *, field_name=None,
               source_column=None, source_value=None) -> dict:
    return {
        "case_id": source_file.case_id, "import_id": source_file.import_id,
        "source_file_id": source_file.id, "source_row_number": row_number,
        "field_name": field_name, "source_column": _sanitize(source_column),
        "source_value": _sanitize(source_value), "error_code": code,
        "severity": severity, "message": message,
    }


def _write_chunk(session, settings, source_file, chunk, seen, counts) -> None:
    if not chunk:
        return
    # First occurrences in this file that are not yet known: claim them in record_identities.
    # The primary key (case_id, record_fingerprint) decides; a concurrent transaction that
    # claimed the same fingerprint wins and this row becomes a duplicate (never stored twice).
    new_ids: dict[str, uuid.UUID] = {}
    for r in chunk:
        if r.accepted and r.fingerprint not in seen and r.fingerprint not in new_ids:
            new_ids[r.fingerprint] = uuid.uuid4()
    claimed = claim_identities(session, source_file.case_id, source_file.import_id, new_ids)
    lost = set(new_ids) - claimed
    seen.update({fp: new_ids[fp] for fp in claimed})
    seen.update(stored_identities(session, source_file.case_id, lost))
    first_rows: set[str] = set()  # claimed fingerprints already emitted as a new record
    records, duplicates, errors, warning_rows = [], [], [], []
    skip = settings.duplicate_record_action == DuplicateAction.SKIPPED.value
    # Set after the case lock is held, so creation order = processing order (used to pick
    # the first occurrence of a fingerprint); not the transaction start time.
    created_at = datetime.now(UTC)

    for result in chunk:
        row_number = result.row.row_number
        if not result.accepted:
            counts.rejected += 1
            errors.extend(
                _error_row(source_file, row_number, e.code, "error", e.message,
                           field_name=e.field_name, source_column=e.source_column,
                           source_value=e.source_value)
                for e in result.errors
            )
            continue

        fp = result.fingerprint
        is_new = fp in claimed and fp not in first_rows
        record_id = new_ids[fp] if is_new else uuid.uuid4()
        stored = True
        if not is_new:
            match = seen[fp]
            counts.duplicates += 1
            duplicates.append({
                "case_id": source_file.case_id, "import_id": source_file.import_id,
                "source_file_id": source_file.id, "duplicate_type": "record",
                "source_row_number": row_number, "cdr_record_id": None if skip else record_id,
                "matched_cdr_record_id": match, "match_basis": "record_fingerprint",
                "match_value": result.fingerprint,
                "action_taken": (DuplicateAction.SKIPPED if skip else DuplicateAction.FLAGGED).value,
            })
            stored = not skip
        else:
            first_rows.add(fp)
            # accepted = new unique records only, so total = accepted + rejected + duplicates
            # (a duplicate is never also counted as accepted, whatever the action).
            counts.accepted += 1
        # Warnings stay linked to the stored record (or to the row if it was skipped).
        for w in result.warnings:
            counts.warnings += 1
            row_warning = _error_row(source_file, row_number, w.code, "warning", w.message,
                                     field_name=w.field_name, source_column=w.source_column,
                                     source_value=w.source_value)
            row_warning["cdr_record_id"] = record_id if stored else None
            warning_rows.append(row_warning)
        if not stored:
            continue

        records.append({
            "id": record_id,
            "case_id": source_file.case_id,
            "import_id": source_file.import_id,
            "source_file_id": source_file.id,
            "source_row_number": row_number,
            "source_values": result.row.values,
            "record_fingerprint": result.fingerprint,
            "source_file": source_file.original_filename,
            "created_at": created_at,
            **{name: result.normalized[name] for name in (*NORMALIZED_FIELDS, *DERIVED_FIELDS)},
        })

    if records:
        session.execute(insert(CdrRecord), records)
    if new_ids:
        # Check the deferred identity → record reference now, inside this chunk, then defer it
        # again (SET CONSTRAINTS lasts for the rest of the transaction; the next chunk's
        # claims are inserted before their records).
        session.execute(text(f"SET CONSTRAINTS {IDENTITY_FK} IMMEDIATE"))
        session.execute(text(f"SET CONSTRAINTS {IDENTITY_FK} DEFERRED"))
    if duplicates:
        session.execute(insert(DuplicateDetection), duplicates)
    if errors or warning_rows:
        # Uniform keys for executemany: error rows have no cdr_record_id.
        rows = [{**e, "cdr_record_id": e.get("cdr_record_id")} for e in (*errors, *warning_rows)]
        session.execute(insert(ImportValidationError), rows)
