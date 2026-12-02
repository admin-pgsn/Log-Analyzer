"""Upload intake orchestration (Phase 0 Step 5).

    receive(): pre-checks (nothing stored on failure) -> stage (encrypted) -> quarantine
               -> content validation -> malware scan -> stays QUARANTINED until a reviewer acts
    process(): (re)run missing validation / incomplete scan for a quarantined file
    release() / reject(): manual decisions by an authorised reviewer (not the uploader)

Scanner failures (unavailable, timeout, error, inconclusive, unexpected results, partial
reads) are recorded as such and NEVER treated as clean.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass

from app.cdr.intake.content_validation import ContentValidator
from app.cdr.intake.errors import RejectionCode, UploadRejected
from app.cdr.intake.filenames import SafeFilename, validate_filename
from app.cdr.intake.policy import FileTypeRule, UploadPolicy, normalize_media_type
from app.cdr.integrations.ports import MalwareScanner, ScanResult, ScanVerdict
from app.cdr.models.file_object import FilePurpose, FileStatus, ScanStatus
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.storage.errors import FileIntegrityError, InvalidFileState
from app.cdr.storage.file_store import FileStore, StoredFile
from app.cdr.storage.quarantine import QuarantineStore

SCANNER_ACTOR = "system:d3-malware-scan"
RESCANNABLE = frozenset(
    {
        ScanStatus.PENDING.value,
        ScanStatus.UNAVAILABLE.value,
        ScanStatus.TIMEOUT.value,
        ScanStatus.ERROR.value,
        ScanStatus.INCONCLUSIVE.value,
    }
)


@dataclass(frozen=True)
class IntakeResult:
    file_id: uuid.UUID
    status: str
    quarantine_reason: str | None
    scan_status: str | None
    validation_passed: bool | None
    failure_code: str | None


class UploadIntake:
    def __init__(self, store: FileStore, scanner: MalwareScanner, policy: UploadPolicy) -> None:
        self._store = store
        self._scanner = scanner
        self._policy = policy
        self._quarantine = QuarantineStore(store)
        self._validator = ContentValidator(policy)

    # ------------------------------------------------------------------ receive
    def receive(
        self,
        source: Iterable[bytes],
        *,
        filename: str | None,
        declared_media_type: str | None,
        created_by: str,
        case_id: str | None = None,
        declared_size: int | None = None,
        purpose: FilePurpose = FilePurpose.TOWER_SOURCE,
    ) -> IntakeResult:
        safe, rule, declared = self._precheck(
            filename, declared_media_type, declared_size, created_by, case_id
        )
        staged = self._store.stage(
            source,
            purpose=purpose,
            created_by=created_by,
            case_id=case_id,
            original_file_name=safe.original,
            declared_media_type=declared,
            max_bytes=rule.max_bytes,
        )
        self._quarantine.quarantine(staged.file_id, actor=created_by, reason="awaiting_validation")
        return self.process(staged.file_id, actor=created_by)

    def _precheck(
        self,
        filename: str | None,
        declared_media_type: str | None,
        declared_size: int | None,
        actor: str,
        case_id: str | None,
    ) -> tuple[SafeFilename, FileTypeRule, str | None]:
        extension = None
        try:
            safe = validate_filename(filename)
            extension = safe.extension
            rule = self._policy.rule_for(safe.extension)
            if rule is None:
                raise UploadRejected(
                    RejectionCode.EXTENSION_NOT_ALLOWED, "this file type is not accepted"
                )
            declared = normalize_media_type(declared_media_type)
            if declared is not None and declared not in rule.allowed_declared_media_types:
                raise UploadRejected(
                    RejectionCode.DECLARED_MEDIA_TYPE_NOT_ALLOWED,
                    "the declared media type does not match an accepted type",
                )
            if declared_size is not None and declared_size > rule.max_bytes:
                raise UploadRejected(
                    RejectionCode.DECLARED_SIZE_TOO_LARGE,
                    f"files of this type may not exceed {rule.max_bytes} bytes",
                )
            return safe, rule, declared
        except UploadRejected as rejection:
            self._record_precheck(rejection, actor, case_id, extension, declared_size)
            raise

    def _record_precheck(
        self,
        rejection: UploadRejected,
        actor: str,
        case_id: str | None,
        extension: str | None,
        declared_size: int | None,
    ) -> None:
        attempt_id = str(uuid.uuid4())
        with self._store.sessions.begin() as session:
            append_event(
                session,
                event_type=EventType.UPLOAD_PRECHECK_REJECTED,
                aggregate_key="intake:precheck",
                actor=actor,
                target_type="upload_attempt",
                target_id=attempt_id,
                case_id=case_id,
                # Never the file name: only the reason, the (accepted-format) extension and size.
                details={
                    "code": rejection.code.value,
                    "extension": extension if extension and len(extension) <= 10 else None,
                    "declared_size": declared_size,
                    "stored": False,
                },
            )

    # ------------------------------------------------------------------ processing
    def process(self, file_id: uuid.UUID, *, actor: str) -> IntakeResult:
        """Run whatever is still missing (validation, scan) for a quarantined file."""
        info = self._store.get(file_id)
        if info.status != FileStatus.QUARANTINED.value:
            raise InvalidFileState(f"file {file_id} is not quarantined (status {info.status})")
        row = self._row(file_id)
        try:
            if row["validation_report"] is None:
                info = self._validate(file_id, actor)
                if info.status != FileStatus.QUARANTINED.value:
                    return self._result(file_id)
            if self._row(file_id)["scan_status"] in RESCANNABLE:
                self._scan(file_id)
        except FileIntegrityError as exc:
            self._quarantine.fail_integrity(file_id, actor=actor, problem=str(exc))
            raise
        return self._result(file_id)

    def rescan(self, file_id: uuid.UUID, *, actor: str) -> IntakeResult:
        if self._row(file_id)["scan_status"] not in RESCANNABLE:
            raise InvalidFileState("only files with an incomplete scan can be rescanned")
        return self.process(file_id, actor=actor)

    def _validate(self, file_id: uuid.UUID, actor: str) -> StoredFile:
        row = self._row(file_id)
        rule = self._policy.rule_for(validate_filename(row["original_file_name"]).extension)
        with self._store.open_quarantined(file_id, actor=actor) as download:
            report = self._validator.validate(rule, download.iter_chunks(), row["size_bytes"])
        return self._quarantine.record_validation(
            file_id,
            actor=actor,
            report=report.to_dict(),
            passed=report.passed,
            detected_media_type=report.detected_media_type,
            failure_code=report.failure_code,
        )

    def _scan(self, file_id: uuid.UUID) -> StoredFile:
        size = self._row(file_id)["size_bytes"]
        timeout = self._policy.scan_timeout_seconds
        executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="d3-scan")
        try:
            with self._store.open_quarantined(file_id, actor=SCANNER_ACTOR) as download:
                future = executor.submit(
                    self._scanner.scan,
                    download.iter_chunks(),
                    size_bytes=size,
                    scan_reference=str(file_id),
                    timeout_seconds=timeout,
                )
                try:
                    result = future.result(timeout=timeout)
                except FutureTimeout:
                    result = _failed(ScanVerdict.TIMEOUT, f"no result within {timeout} s")
                except FileIntegrityError:
                    raise
                except (ConnectionError, OSError):
                    result = _failed(ScanVerdict.UNAVAILABLE, "scanner could not be reached")
                except Exception as exc:  # noqa: BLE001 - any scanner fault is a failed scan
                    result = _failed(ScanVerdict.ERROR, f"scanner failed: {type(exc).__name__}")
        finally:
            executor.shutdown(wait=False, cancel_futures=True)
        return self._quarantine.record_scan(
            file_id, actor=SCANNER_ACTOR, result=_sanitize(result, size)
        )

    # ------------------------------------------------------------------ manual decisions
    def release(self, file_id: uuid.UUID, *, reviewer: str, note: str) -> StoredFile:
        return self._quarantine.approve_release(file_id, reviewer=reviewer, note=note)

    def reject(self, file_id: uuid.UUID, *, reviewer: str, note: str) -> StoredFile:
        return self._quarantine.reject(file_id, reviewer=reviewer, note=note)

    # ------------------------------------------------------------------ helpers
    def _row(self, file_id: uuid.UUID) -> dict:
        from app.cdr.models.file_object import FileObject  # local import keeps module light

        with self._store.sessions() as session:
            row = session.get(FileObject, file_id)
            return {
                "validation_report": row.validation_report,
                "scan_status": row.scan_status,
                "size_bytes": row.size_bytes,
                "original_file_name": row.original_file_name,
                "status": row.status,
                "quarantine_reason": row.quarantine_reason,
            }

    def _result(self, file_id: uuid.UUID) -> IntakeResult:
        row = self._row(file_id)
        report = row["validation_report"] or {}
        return IntakeResult(
            file_id=file_id,
            status=row["status"],
            quarantine_reason=row["quarantine_reason"],
            scan_status=row["scan_status"],
            validation_passed=report.get("passed") if report else None,
            failure_code=report.get("failure_code") if report else None,
        )


def _failed(verdict: ScanVerdict, detail: str) -> ScanResult:
    return ScanResult(verdict=verdict, engine="d3-intake", detail=detail)


def _sanitize(result: object, size: int) -> ScanResult:
    """Never accept a malformed or partial 'clean' answer."""
    if not isinstance(result, ScanResult) or not isinstance(result.verdict, ScanVerdict):
        return _failed(ScanVerdict.ERROR, "scanner returned an invalid result")
    if result.verdict is ScanVerdict.CLEAN and result.scanned_bytes != size:
        return ScanResult(
            verdict=ScanVerdict.INCONCLUSIVE,
            engine=result.engine,
            engine_version=result.engine_version,
            signature_version=result.signature_version,
            detail=f"scanner reported clean after reading {result.scanned_bytes} of {size} bytes",
            scanned_bytes=result.scanned_bytes,
        )
    return result
