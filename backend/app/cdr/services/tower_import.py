"""D3-01 tower master data import service (development foundation; not production ready).

Workflows (plan section 5.4 / roadmap D3-01; operation ids PROPOSED, contract C-15):

* ``submit`` (``cdr.d3.tower.import``): Step 5 upload intake stores the CSV encrypted in
  quarantine (pre-checks, content validation, malware scan); a ``tower_import_batch`` is
  created ``awaiting_release``. A file whose plaintext SHA-256 was already imported is a
  duplicate: the batch becomes ``rejected_duplicate`` and the system rejects the quarantined
  file. A rejected upload (content or malware) makes the batch ``rejected_content``.
* validate-only (``submit(..., validate_only=True)``): the quarantined file is parsed for D3
  validation only (row errors, counts); nothing is imported; the batch ends
  ``validated_only`` and the system rejects the quarantined file, so a validate-only upload
  can never be released or imported.
* ``release`` (``cdr.d3.upload.review``): a DIFFERENT user than the uploader approves the
  release (Step 5 ``approve_release`` enforces it again), then the import runs.
* ``reject`` (``cdr.d3.upload.review``): manual rejection of the quarantined file.
* import (also ``resume_import`` with ``cdr.d3.tower.import`` after an interruption): one
  transaction under an advisory lock: duplicate check, validation of the released (verified)
  file, history decisions with ``app.cdr.domain.tower_history``, version rows, row errors,
  counts and audit events. Any failure rolls the whole import back; the batch is then
  marked ``failed`` in a separate transaction.

Security: every call needs a ``SecurityContext`` that already holds an ALLOW decision for
the operation (made by the Step 7 enforcement; tower data is not case data). Owner decisions
2026-11-08: the two-person rule uses the EFFECTIVE HUMAN identity (the subject of a human
principal, or the identity provider's ``on_behalf_of`` of a service principal); a service
principal without one is refused. The intent ``validate_only`` and a deterministic import
fingerprint are stored at batch creation in the write-once ``identifier_format`` (no new
migration: a new head would require changing a Phase 0 test); a validate-only batch is never
released or imported. Duplicates = same fingerprint (content SHA-256, effective date,
identifier format, operator code, source type) as a completed / partially completed batch.
Files over 20 MB are refused before anything is stored.

Custody of the tower FILE is recorded by the Phase 0 file events (staged, quarantined,
validated, scanned, release approved, released, rejected); the tower events below are audit
events defined here so the frozen Phase 0 outbox writer stays unchanged (same approach as
``notification.failed`` in Step 8).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.domain.country_profile import get_profile
from app.cdr.domain.hashing import canonical_json, sha256_hex
from app.cdr.domain.tower_history import batch_counts, plan_version_change
from app.cdr.importers import tower_csv
from app.cdr.importers.tower_csv import TowerFileError, normalise_column_map, validate_tower_csv
from app.cdr.importers.tower_xlsx import XLSX_MEDIA_TYPE, xlsx_to_csv
from app.cdr.intake.service import UploadIntake
from app.cdr.models.file_object import FilePurpose, FileStatus, ScanStatus
from app.cdr.models.tower import TowerBatchStatus, TowerImportBatch, TowerSourceType
from app.cdr.outbox.custody_extension import append_custody_event, is_phase1_custody
from app.cdr.outbox.writer import append_event
from app.cdr.repositories import towers as repo
from app.cdr.security.context import PrincipalKind, SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.errors import ServiceDenied, ServiceRefused
from app.cdr.storage.file_store import FileStore

SYSTEM_ACTOR = "system:d3-tower-import"
PRECHECK_AGGREGATE = "tower_import:precheck"
CHUNK_BYTES = 64 * 1024
OPERATOR_CODE_PATTERN = re.compile(r"^[A-Z0-9_-]{1,16}$")  # C-03 code list PENDING
TERMINAL = frozenset(
    {
        TowerBatchStatus.VALIDATED_ONLY.value,
        TowerBatchStatus.COMPLETED.value,
        TowerBatchStatus.PARTIALLY_COMPLETED.value,
        TowerBatchStatus.FAILED.value,
        TowerBatchStatus.REJECTED_DUPLICATE.value,
        TowerBatchStatus.REJECTED_CONTENT.value,
    }
)


class TowerEventType(StrEnum):
    """Audit events of the tower import (PROPOSED names, plan 5.4)."""

    IMPORT_REQUESTED = "tower.import.requested"
    IMPORT_VALIDATED = "tower.import.validated"
    IMPORT_COMPLETED = "tower.import.completed"
    IMPORT_REJECTED = "tower.import.rejected"
    IMPORT_FAILED = "tower.import.failed"
    IMPORT_REFUSED = "tower.import.refused"  # refused before anything was stored
    VERSION_CREATED = "tower.version.created"


class TowerImportDenied(ServiceDenied):
    """The caller lacks the required ALLOW decision, or separation of duties is violated."""


class TowerImportRefused(ServiceRefused):
    """The request is not acceptable (parameters, batch state). Carries a code only."""


@dataclass(frozen=True)
class ImportParameters:
    source_type: str
    effective_from: datetime
    area_code_base: str = "dec"
    cell_identity_base: str = "dec"
    gnb_id_bits: int | None = None
    operator_code: str | None = None
    source_reference: str | None = None
    # "csv" or "xlsx" (O3 proposed default: first worksheet, converted, same validation as CSV).
    # Part of identifier_format and therefore of the fingerprint; CSV fingerprints are unchanged.
    file_format: str = "csv"
    # Step D: per-upload {standard column: source header}. Normalised in __post_init__ to the
    # non-identity part (or None); stored in identifier_format ONLY when not None, so batches
    # without a real mapping keep the exact pre-Step-D identifier_format and fingerprint.
    column_map: dict[str, str] | None = None
    # Phase 2D: country profile ("india" | "nepal"); None = D3_TOWER_PROFILE (code default
    # nepal). Stored in identifier_format ONLY for india, so Nepal batches keep the exact
    # pre-2D identifier_format and fingerprint; a stored batch is always re-validated with the
    # profile it was created under, never with the current environment.
    tower_profile: str | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "tower_profile", get_profile(self.tower_profile).code)
        except ValueError:
            raise TowerImportRefused("unknown_tower_profile") from None
        try:
            object.__setattr__(self, "column_map", normalise_column_map(self.column_map))
        except TowerFileError as exc:
            raise TowerImportRefused(exc.code) from None
        try:
            TowerSourceType(self.source_type)
        except ValueError:
            raise TowerImportRefused("unknown_source_type") from None
        if self.effective_from.tzinfo is None or self.effective_from.utcoffset() is None:
            raise TowerImportRefused("effective_from_without_offset")
        if self.area_code_base not in ("dec", "hex") or self.cell_identity_base not in (
            "dec",
            "hex",
        ):
            raise TowerImportRefused("unknown_base")
        if self.gnb_id_bits is not None and not 22 <= self.gnb_id_bits <= 32:
            raise TowerImportRefused("gnb_id_bits_out_of_range")
        if self.operator_code is not None and not OPERATOR_CODE_PATTERN.match(self.operator_code):
            raise TowerImportRefused("invalid_operator_code")
        if self.source_reference is not None and not 0 < len(self.source_reference) <= 255:
            raise TowerImportRefused("invalid_source_reference")
        if self.file_format not in ("csv", "xlsx"):
            raise TowerImportRefused("unsupported_file_type")

    def identifier_format(self) -> dict:
        fmt: dict = {
            "format": self.file_format,
            "columns": "PROPOSED-C-02",
            "area_code": self.area_code_base,
            "cell_identity": self.cell_identity_base,
            "gnb_id_bits": self.gnb_id_bits,
        }
        if self.tower_profile != "nepal":
            fmt["tower_profile"] = self.tower_profile
        if self.column_map:  # only a non-identity mapping changes the stored format
            fmt["column_map"] = dict(self.column_map)
        return fmt

    def fingerprint(self, content_sha256: str) -> str:
        """Deterministic import fingerprint (owner decision S-2, 2026-11-08)."""
        return sha256_hex(
            canonical_json(
                {
                    "fingerprint": "d3-tower-import-v1",
                    "content_sha256": content_sha256,
                    "effective_from": self.effective_from.astimezone(UTC).isoformat(),
                    "identifier_format": self.identifier_format(),
                    "operator_code": self.operator_code,
                    "source_type": self.source_type,
                }
            )
        )


@dataclass(frozen=True)
class BatchResult:
    batch_id: uuid.UUID
    file_id: uuid.UUID
    status: str
    failure_reason: str | None
    duplicate_of_batch_id: uuid.UUID | None
    counts: dict[str, int]


def _require(ctx: SecurityContext, operation: ProtectedOperation) -> str:
    if not isinstance(ctx, SecurityContext) or not ctx.allowed(operation, None):
        raise TowerImportDenied(f"no ALLOW decision for {operation.value}")
    return ctx.principal.subject_id


def _human(ctx: SecurityContext, operation: ProtectedOperation) -> tuple[str, str | None]:
    """(effective human identity, acting service subject or None) - owner decision F-2.

    Only identity-provider facts on the validated ``Principal`` are used, never request data.
    """
    _require(ctx, operation)
    return effective_identity(ctx)


def effective_identity(ctx: SecurityContext) -> tuple[str, str | None]:
    """(effective human identity, acting service subject or None); no decision check."""
    principal = ctx.principal
    if principal.kind is PrincipalKind.HUMAN:
        return principal.subject_id, None
    if principal.kind is PrincipalKind.SERVICE and principal.on_behalf_of:
        return principal.on_behalf_of, principal.subject_id
    raise TowerImportDenied("a service principal needs an effective human identity")


def _validate_only_batch(batch: TowerImportBatch) -> bool:
    return bool((batch.identifier_format or {}).get("validate_only"))


def _result(batch: TowerImportBatch) -> BatchResult:
    return BatchResult(
        batch_id=batch.batch_id,
        file_id=batch.file_id,
        status=batch.status,
        failure_reason=batch.failure_reason,
        duplicate_of_batch_id=batch.duplicate_of_batch_id,
        counts={
            "total": batch.count_total,
            "accepted": batch.count_accepted,
            "rejected": batch.count_rejected,
            "warnings": batch.count_warnings,
            "new_versions": batch.count_new_versions,
            "closed_versions": batch.count_closed_versions,
            "unchanged": batch.count_unchanged,
        },
    )


def _event(
    session: Session,
    event_type: TowerEventType,
    actor: str,
    batch_id: uuid.UUID,
    details: dict,
    *,
    target_type: str = "tower_import_batch",
    target_id: str | None = None,
) -> None:
    # tower.import.completed is a custody event (P1-B9 Option A); the others stay audit events.
    writer = append_custody_event if is_phase1_custody(event_type) else append_event
    writer(
        session,
        event_type=event_type,  # type: ignore[arg-type]
        aggregate_key=f"tower_batch:{batch_id}",
        actor=actor,
        target_type=target_type,
        target_id=target_id or str(batch_id),
        details=details,
    )


class TowerImportService:
    def __init__(self, store: FileStore, intake: UploadIntake) -> None:
        self._store = store
        self._intake = intake
        self._sessions: sessionmaker[Session] = store.sessions
        self._max_bytes = tower_csv.MAX_BYTES

    # ------------------------------------------------------------------ submit
    def submit(
        self,
        ctx: SecurityContext,
        source: Iterable[bytes],
        *,
        filename: str,
        declared_media_type: str | None,
        parameters: ImportParameters,
        validate_only: bool = False,
        declared_size: int | None = None,
    ) -> BatchResult:
        actor, via = _human(ctx, ProtectedOperation.TOWER_IMPORT)
        name = filename.lower() if isinstance(filename, str) else ""
        extension = "csv" if name.endswith(".csv") else "xlsx" if name.endswith(".xlsx") else None
        if extension is None:
            self._refused(actor, via, "unsupported_file_type", declared_size)
        if extension != parameters.file_format:
            self._refused(actor, via, "format_mismatch", declared_size)
        media = (declared_media_type or "").split(";")[0].strip().lower()
        if extension == "xlsx" and media != XLSX_MEDIA_TYPE:
            self._refused(actor, via, "xlsx_media_type_required", declared_size)
        data = self._buffer(source, declared_size, actor, via)
        intake = self._intake.receive(
            _chunks(data),
            filename=filename,
            declared_media_type=declared_media_type,
            created_by=actor,
            declared_size=declared_size,
            purpose=FilePurpose.TOWER_SOURCE,
        )
        batch_id = uuid.uuid4()
        with self._sessions.begin() as session:
            file_row = repo.file_of(session, intake.file_id)
            fingerprint = parameters.fingerprint(file_row.content_sha256)
            batch = TowerImportBatch(
                batch_id=batch_id,
                file_id=intake.file_id,
                source_type=parameters.source_type,
                source_reference=parameters.source_reference,
                operator_code=parameters.operator_code,
                # write-once (migration 0004 guard): intent and fingerprint never change
                identifier_format=parameters.identifier_format()
                | {"validate_only": validate_only, "import_fingerprint": fingerprint},
                effective_from=parameters.effective_from,
                requested_by=actor,
            )
            session.add(batch)
            session.flush()
            _event(
                session,
                TowerEventType.IMPORT_REQUESTED,
                actor,
                batch_id,
                {
                    "file_id": str(intake.file_id),
                    "validate_only": validate_only,
                    "source_type": parameters.source_type,
                    "effective_from": parameters.effective_from.isoformat(),
                    "via_service": via,
                },
            )
            if intake.status != FileStatus.QUARANTINED.value:
                self._finish(
                    session,
                    batch,
                    TowerBatchStatus.REJECTED_CONTENT,
                    actor,
                    intake.failure_code or f"upload_{intake.status}",
                )
                return _result(batch)
            duplicate = repo.completed_duplicate(session, fingerprint, batch_id)
            if duplicate is not None and not validate_only:
                batch.duplicate_of_batch_id = duplicate
                self._finish(
                    session, batch, TowerBatchStatus.REJECTED_DUPLICATE, actor, "duplicate_content"
                )
                result = _result(batch)
        if duplicate is not None and not validate_only:
            self._system_reject(intake.file_id, f"duplicate of tower import batch {duplicate}")
            return result
        if validate_only:
            return self._validate_only(batch_id, actor)
        return self._load_result(batch_id)

    def _buffer(
        self, source: Iterable[bytes], declared_size: int | None, actor: str, via: str | None
    ) -> bytes:
        """Owner decision F-1: more than 20 MB is refused BEFORE anything is stored."""
        if declared_size is not None and declared_size > self._max_bytes:
            self._refused(actor, via, "file_too_large", declared_size)
        parts: list[bytes] = []
        size = 0
        for chunk in source:
            size += len(chunk)
            if size > self._max_bytes:
                self._refused(actor, via, "file_too_large", declared_size)
            parts.append(bytes(chunk))
        return b"".join(parts)

    def _refused(self, actor: str, via: str | None, code: str, declared_size: int | None) -> None:
        with self._sessions.begin() as session:
            append_event(
                session,
                event_type=TowerEventType.IMPORT_REFUSED,  # type: ignore[arg-type]
                aggregate_key=PRECHECK_AGGREGATE,
                actor=actor,
                target_type="tower_import_request",
                target_id=str(uuid.uuid4()),
                details={
                    "code": code,
                    "declared_size": declared_size,
                    "stored": False,
                    "via_service": via,
                },
            )
        raise TowerImportRefused(code)

    def _system_reject(self, file_id: uuid.UUID, note: str) -> None:
        """Reject a quarantined file that can never be imported (only while review is pending)."""
        with self._sessions() as session:
            row = repo.file_of(session, file_id)
            pending = row.status == FileStatus.QUARANTINED.value and row.review_status == "pending"
        if pending:
            self._intake.reject(file_id, reviewer=SYSTEM_ACTOR, note=note)

    def _finish(
        self,
        session: Session,
        batch: TowerImportBatch,
        status: TowerBatchStatus,
        actor: str,
        reason: str | None,
    ) -> None:
        if batch.status == TowerBatchStatus.AWAITING_RELEASE.value and status in (
            TowerBatchStatus.VALIDATED_ONLY,
            TowerBatchStatus.PROCESSING,
        ):
            batch.status = TowerBatchStatus.VALIDATING.value
            session.flush()
        batch.status = status.value
        batch.failure_reason = reason
        session.flush()
        if status in (TowerBatchStatus.REJECTED_CONTENT, TowerBatchStatus.REJECTED_DUPLICATE):
            _event(
                session,
                TowerEventType.IMPORT_REJECTED,
                actor,
                batch.batch_id,
                {
                    "status": status.value,
                    "reason": reason,
                    "duplicate_of_batch_id": (
                        str(batch.duplicate_of_batch_id) if batch.duplicate_of_batch_id else None
                    ),
                },
            )
        session.refresh(batch)

    # ------------------------------------------------------------------ validate-only
    def _validate_only(self, batch_id: uuid.UUID, actor: str) -> BatchResult:
        try:
            result = self._validate_only_in(batch_id, actor)
        except Exception as exc:  # noqa: BLE001 - recorded as failed, never releasable
            result = self._mark_failed(batch_id, actor, _failure_code(exc))
        # A validate-only upload is never released: the system rejects the quarantined file.
        self._system_reject(result.file_id, "validate-only check; not for import")
        return result

    def _validate_only_in(self, batch_id: uuid.UUID, actor: str) -> BatchResult:
        with self._sessions.begin() as session:
            batch = repo.get_batch(session, batch_id, for_update=True)
            file_row = repo.file_of(session, batch.file_id)
            problem = _not_inspectable(file_row)
            if problem:
                self._finish(session, batch, TowerBatchStatus.REJECTED_CONTENT, actor, problem)
                return _result(batch)
            batch.status = TowerBatchStatus.VALIDATING.value
            session.flush()
            content = self._read(batch.file_id, actor, quarantined=True)
            report, code = self._validate(batch, content)
            if report is None:
                self._finish(session, batch, TowerBatchStatus.REJECTED_CONTENT, actor, code)
                result = _result(batch)
            else:
                for issue in report.issues:
                    repo.add_issue(session, batch_id, issue)
                self._set_counts(batch, report)
                batch.status = TowerBatchStatus.VALIDATED_ONLY.value
                session.flush()
                _event(
                    session,
                    TowerEventType.IMPORT_VALIDATED,
                    actor,
                    batch_id,
                    {"counts": _result(batch).counts, "imported": False},
                )
                session.refresh(batch)
                result = _result(batch)
        return result

    # ------------------------------------------------------------------ review decisions
    def release(self, ctx: SecurityContext, batch_id: uuid.UUID, *, note: str) -> BatchResult:
        reviewer, _via = _human(ctx, ProtectedOperation.UPLOAD_REVIEW)
        batch = self._pending(batch_id)
        if reviewer == batch.requested_by:
            raise TowerImportDenied("the uploader cannot release their own tower file")
        # Step 5 enforces again: clean scan, passed validation, note, reviewer != uploader.
        self._intake.release(batch.file_id, reviewer=reviewer, note=note)
        return self._import(batch_id, actor=reviewer)

    def reject(self, ctx: SecurityContext, batch_id: uuid.UUID, *, note: str) -> BatchResult:
        reviewer, _via = _human(ctx, ProtectedOperation.UPLOAD_REVIEW)
        batch = self._pending(batch_id)
        self._intake.reject(batch.file_id, reviewer=reviewer, note=note)
        with self._sessions.begin() as session:
            batch = repo.get_batch(session, batch_id, for_update=True)
            self._finish(
                session, batch, TowerBatchStatus.REJECTED_CONTENT, reviewer, "rejected_by_reviewer"
            )
            return _result(batch)

    def resume_import(self, ctx: SecurityContext, batch_id: uuid.UUID) -> BatchResult:
        """Run the import of a batch whose file was released but not yet imported."""
        actor, _via = _human(ctx, ProtectedOperation.TOWER_IMPORT)
        batch = self._pending(batch_id)
        with self._sessions() as session:
            if repo.file_of(session, batch.file_id).status != FileStatus.FINAL.value:
                raise TowerImportRefused("file_not_released")
        return self._import(batch_id, actor=actor)

    def _pending(self, batch_id: uuid.UUID) -> TowerImportBatch:
        with self._sessions() as session:
            batch = repo.get_batch(session, batch_id)
            if batch is None:
                raise TowerImportRefused("batch_not_found")
            if batch.status != TowerBatchStatus.AWAITING_RELEASE.value:
                raise TowerImportRefused("batch_not_awaiting_release")
            if batch.identifier_format.get("format") not in ("csv", "xlsx"):
                raise TowerImportRefused("unsupported_format")
            if _validate_only_batch(batch):
                raise TowerImportRefused("validate_only_batch")  # owner decision D-1
            session.expunge(batch)
            return batch

    # ------------------------------------------------------------------ import
    def _import(self, batch_id: uuid.UUID, *, actor: str) -> BatchResult:
        try:
            with self._sessions.begin() as session:
                return self._import_in(session, batch_id, actor)
        except Exception as exc:  # noqa: BLE001 - every failure is rolled back and recorded
            return self._mark_failed(batch_id, actor, _failure_code(exc))

    def _mark_failed(self, batch_id: uuid.UUID, actor: str, reason: str) -> BatchResult:
        with self._sessions.begin() as session:
            batch = repo.get_batch(session, batch_id, for_update=True)
            if batch.status not in TERMINAL:
                batch.status = TowerBatchStatus.FAILED.value
                batch.failure_reason = reason
                session.flush()
                _event(
                    session,
                    TowerEventType.IMPORT_FAILED,
                    actor,
                    batch_id,
                    {"reason": reason, "rolled_back": True},
                )
            session.refresh(batch)
            return _result(batch)

    def _import_in(self, session: Session, batch_id: uuid.UUID, actor: str) -> BatchResult:
        repo.lock_imports(session)
        batch = repo.get_batch(session, batch_id, for_update=True)
        if batch.status != TowerBatchStatus.AWAITING_RELEASE.value:
            raise TowerImportRefused("batch_not_awaiting_release")
        if _validate_only_batch(batch):
            raise TowerImportRefused("validate_only_batch")
        file_row = repo.file_of(session, batch.file_id)
        if file_row.status != FileStatus.FINAL.value:
            raise TowerImportRefused("file_not_released")
        duplicate = repo.completed_duplicate(
            session, batch.identifier_format["import_fingerprint"], batch_id
        )
        if duplicate is not None:
            batch.duplicate_of_batch_id = duplicate
            self._finish(
                session, batch, TowerBatchStatus.REJECTED_DUPLICATE, actor, "duplicate_content"
            )
            return _result(batch)
        batch.status = TowerBatchStatus.VALIDATING.value
        session.flush()
        content = self._read(batch.file_id, actor, quarantined=False)
        report, code = self._validate(batch, content)
        if report is None or report.accepted == 0:
            if report is not None:
                for issue in report.issues:
                    repo.add_issue(session, batch_id, issue)
                self._set_counts(batch, report)
            self._finish(
                session, batch, TowerBatchStatus.REJECTED_CONTENT, actor, code or "no_valid_rows"
            )
            return _result(batch)

        batch.status = TowerBatchStatus.PROCESSING.value
        session.flush()
        for issue in report.issues:
            repo.add_issue(session, batch_id, issue)
        self._set_counts(batch, report)

        actions = []
        history_errors = 0
        for record in report.records:
            attributes = repo.record_attributes(record, batch.operator_code)
            action = plan_version_change(
                repo.stored_versions(session, record.key.logical_key),
                attributes,
                batch.effective_from,
            )
            actions.append(action)
            if action.kind == "error":
                history_errors += 1
                repo.add_issue(
                    session,
                    batch_id,
                    tower_csv.RowIssue(
                        record.row_number,
                        "effective_from",
                        action.error_code,
                        "error",
                        _HISTORY_MESSAGES[action.error_code],
                    ),
                )
                continue
            if action.kind == "update":
                repo.close_version(session, action.close_version_id, action.close_at)
            if action.kind in ("initial", "update"):
                version_id = repo.insert_version(
                    session,
                    record=record,
                    batch=batch,
                    valid_from=action.new_valid_from,
                    change_type=action.kind,
                    supersedes_version_id=action.supersedes_version_id,
                )
                append_event(
                    session,
                    event_type=TowerEventType.VERSION_CREATED,  # type: ignore[arg-type]
                    aggregate_key=f"tower:{record.key.logical_key}",
                    actor=actor,
                    target_type="cell_tower_version",
                    target_id=str(version_id),
                    details={
                        "batch_id": str(batch_id),
                        "change_type": action.kind,
                        "supersedes_version_id": action.supersedes_version_id,
                        "valid_from": action.new_valid_from.isoformat(),
                    },
                )
        counts = batch_counts(actions)
        batch.count_accepted = report.accepted - history_errors
        batch.count_rejected = report.rejected + history_errors
        batch.count_new_versions = counts["new_versions"]
        batch.count_closed_versions = counts["closed_versions"]
        batch.count_unchanged = counts["unchanged"]
        session.flush()
        applied = counts["new_versions"] + counts["unchanged"]
        if applied == 0:
            batch.status = TowerBatchStatus.FAILED.value
            batch.failure_reason = "no_rows_applied"
        elif batch.count_rejected:
            batch.status = TowerBatchStatus.PARTIALLY_COMPLETED.value
        else:
            batch.status = TowerBatchStatus.COMPLETED.value
        session.flush()
        session.refresh(batch)
        finished = (
            TowerEventType.IMPORT_FAILED
            if batch.status == TowerBatchStatus.FAILED.value
            else TowerEventType.IMPORT_COMPLETED
        )
        _event(
            session,
            finished,
            actor,
            batch_id,
            {
                "status": batch.status,
                "counts": _result(batch).counts,
                "released_by": file_row.reviewed_by,  # trusted Step 5 review record
                "completed_by": actor,
                "requested_by": batch.requested_by,
            },
        )
        return _result(batch)

    # ------------------------------------------------------------------ helpers
    def _read(self, file_id: uuid.UUID, actor: str, *, quarantined: bool) -> bytes:
        opener = self._store.open_quarantined if quarantined else self._store.open_verified
        parts: list[bytes] = []
        size = 0
        with opener(file_id, actor=actor) as download:
            for chunk in download.iter_chunks():
                size += len(chunk)
                if size > self._max_bytes:
                    raise TowerImportRefused("file_too_large")
                parts.append(chunk)
        return b"".join(parts)

    @staticmethod
    def _validate(batch: TowerImportBatch, content: bytes):
        fmt = batch.identifier_format
        try:
            if fmt.get("format") == "xlsx":
                content = xlsx_to_csv(content)  # first worksheet -> the same CSV validation
            return (
                validate_tower_csv(
                    content,
                    effective_from=batch.effective_from,
                    area_code_base=fmt["area_code"],
                    cell_identity_base=fmt["cell_identity"],
                    gnb_id_bits=fmt.get("gnb_id_bits"),
                    # Step D: the mapping stored at upload (write-once) - validate-only,
                    # release and resume all read it from here, never from the request.
                    column_map=fmt.get("column_map"),
                    profile=get_profile(fmt.get("tower_profile") or "nepal"),
                ),
                None,
            )
        except TowerFileError as exc:
            return None, exc.code

    @staticmethod
    def _set_counts(batch: TowerImportBatch, report: tower_csv.ValidationReport) -> None:
        batch.count_total = report.total_rows
        batch.count_accepted = report.accepted
        batch.count_rejected = report.rejected
        batch.count_warnings = report.warnings

    # ------------------------------------------------------------------ reading
    def get_result(self, ctx: SecurityContext, batch_id: uuid.UUID) -> BatchResult:
        _require(ctx, ProtectedOperation.TOWER_READ)
        return self._load_result(batch_id)

    def _load_result(self, batch_id: uuid.UUID) -> BatchResult:
        with self._sessions() as session:
            batch = repo.get_batch(session, batch_id)
            if batch is None:
                raise TowerImportRefused("batch_not_found")
            return _result(batch)

    def errors(self, ctx: SecurityContext, batch_id: uuid.UUID) -> list[dict]:
        _require(ctx, ProtectedOperation.TOWER_READ)
        with self._sessions() as session:
            return [
                {
                    "row_number": e.row_number,
                    "field": e.field_name,
                    "code": e.error_code,
                    "severity": e.severity,
                    "message": e.message,
                }
                for e in repo.batch_errors(session, batch_id)
            ]


_HISTORY_MESSAGES = {
    "validity_conflict": "The effective date is not after the current version of this tower.",
    "no_open_version": "There is no current version of this tower to retire.",
    "reactivation_not_supported": "This tower was closed; reactivation is not supported.",
}


def _not_inspectable(file_row) -> str | None:
    if file_row.status != FileStatus.QUARANTINED.value:
        return f"upload_{file_row.status}"
    if not (file_row.validation_report or {}).get("passed"):
        return "upload_validation_not_passed"
    if file_row.scan_status != ScanStatus.CLEAN.value:
        return f"scan_{file_row.scan_status}"
    return None


def _failure_code(exc: Exception) -> str:
    if isinstance(exc, TowerImportRefused):
        return exc.code
    if isinstance(exc, IntegrityError):
        return "database_constraint_violation"
    return f"error_{type(exc).__name__}"[:64]


def _chunks(data: bytes) -> Iterator[bytes]:
    for start in range(0, len(data), CHUNK_BYTES):
        yield data[start : start + CHUNK_BYTES]
