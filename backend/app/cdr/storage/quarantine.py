"""Quarantine state transitions for uploaded files (Phase 0 Step 5, safeguard 4).

Lifecycle (database trigger enforces the same rules for every role):

    staging --quarantine()--> quarantined
        quarantined --record_validation(failed)--> rejected_content   (bytes kept)
        quarantined --record_scan(detected)------> rejected_malware   (bytes kept)
        quarantined --reject() [manual]----------> rejected_content   (bytes kept)
        quarantined --approve_release() [manual, different user, clean scan,
                                         validation passed, note]--> final (objects/)
        quarantined --integrity problem----------> failed

There is NO automatic release: a clean scan only sets quarantine_reason
"awaiting_manual_release". Rejected files stay encrypted and read-only in quarantine/.
"""

from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

from sqlalchemy.orm import Session

from app.cdr.integrations.ports import ScanResult, ScanVerdict
from app.cdr.models.file_object import FileObject, FileStatus, ReviewStatus, ScanStatus
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.storage.errors import (
    FileIntegrityError,
    FileMissing,
    FileNotFoundInStore,
    InvalidFileState,
    ReleaseDenied,
    StorageError,
)
from app.cdr.storage.file_store import (
    FileStore,
    StoredFile,
    _fsync_dir,
    _hash_details,
    _make_read_only,
    _make_writable,
)

MAX_DETAIL_CHARS = 500


class QuarantineStore:
    def __init__(self, store: FileStore) -> None:
        self._store = store
        self._layout = store.layout
        self._sessions = store.sessions

    # ------------------------------------------------------------------ enter quarantine
    def quarantine(self, file_id: uuid.UUID, *, actor: str, reason: str) -> StoredFile:
        failure: StorageError | None = None
        with self._sessions.begin() as session:
            row = self._lock(session, file_id)
            if row.status != FileStatus.STAGING.value or row.content_sha256 is None:
                raise InvalidFileState(f"file {file_id} cannot enter quarantine ({row.status})")
            staged = self._layout.staged_path(file_id)
            target = self._layout.quarantine_path(file_id)
            source = staged if staged.exists() else target if target.exists() else None
            if source is None:
                self._store._fail_row(session, row, actor, "file_missing", EventType.FILE_MISSING)
                failure = FileMissing(f"staged file for {file_id} is missing")
            else:
                problem = self._store._verify_against_row(source, row)
                if problem:
                    moved = self._layout.move_to_orphaned(source, "integrity")
                    self._store._fail_row(
                        session,
                        row,
                        actor,
                        "integrity_mismatch_before_quarantine",
                        EventType.FILE_INTEGRITY_FAILURE,
                        extra={"problem": problem, "moved_to": moved.name},
                    )
                    failure = FileIntegrityError(problem)
                else:
                    self.complete_quarantine(session, row, source, actor, reason)
                    return StoredFile.from_row(row)
        raise failure

    def complete_quarantine(
        self, session: Session, row: FileObject, source: Path, actor: str, reason: str
    ) -> None:
        target = self._layout.quarantine_path(row.file_id)
        if source != target:
            os.replace(source, target)
            _fsync_dir(target.parent)
        _make_read_only(target)
        row.status = FileStatus.QUARANTINED.value
        row.quarantine_reason = reason
        row.scan_status = ScanStatus.PENDING.value
        row.review_status = ReviewStatus.PENDING.value
        self._event(
            session,
            row,
            EventType.FILE_QUARANTINED,
            actor,
            _hash_details(row) | {"reason": reason, "recovered": source == target},
        )

    # ------------------------------------------------------------------ results
    def record_validation(
        self,
        file_id: uuid.UUID,
        *,
        actor: str,
        report: dict,
        passed: bool,
        detected_media_type: str | None,
        failure_code: str | None,
    ) -> StoredFile:
        with self._sessions.begin() as session:
            row = self._lock_quarantined(session, file_id)
            row.validation_report = report
            if detected_media_type and row.detected_media_type is None:
                row.detected_media_type = detected_media_type
            self._event(
                session,
                row,
                EventType.FILE_VALIDATED,
                actor,
                {
                    "passed": passed,
                    "failure_code": failure_code,
                    "detected_media_type": detected_media_type,
                    "finding_codes": [f["code"] for f in report.get("findings", [])],
                },
            )
            if passed:
                row.quarantine_reason = "awaiting_malware_scan"
            else:
                self._reject_row(
                    session,
                    row,
                    FileStatus.REJECTED_CONTENT,
                    failure_code or "validation_failed",
                    actor,
                    {"stage": "validation"},
                )
            session.flush()
            return StoredFile.from_row(row)

    def record_scan(self, file_id: uuid.UUID, *, actor: str, result: ScanResult) -> StoredFile:
        with self._sessions.begin() as session:
            row = self._lock_quarantined(session, file_id)
            row.scan_status = result.verdict.value
            row.scan_details = {
                "engine": result.engine,
                "engine_version": result.engine_version,
                "signature_version": result.signature_version,
                "threat_names": list(result.threat_names),
                "detail": (result.detail or "")[:MAX_DETAIL_CHARS] or None,
                "scanned_bytes": result.scanned_bytes,
                "scanned_at": datetime.now(UTC).isoformat(),
            }
            self._event(
                session,
                row,
                EventType.FILE_SCANNED,
                actor,
                {
                    "verdict": result.verdict.value,
                    "engine": result.engine,
                    "signature_version": result.signature_version,
                    "threat_names": list(result.threat_names),
                },
            )
            if result.verdict is ScanVerdict.DETECTED:
                self._reject_row(
                    session,
                    row,
                    FileStatus.REJECTED_MALWARE,
                    "malware_detected",
                    actor,
                    {"stage": "malware_scan", "threat_names": list(result.threat_names)},
                )
            elif result.verdict is ScanVerdict.CLEAN:
                row.quarantine_reason = "awaiting_manual_release"
            else:  # never treated as clean
                row.quarantine_reason = f"scan_{result.verdict.value}"
            session.flush()
            return StoredFile.from_row(row)

    # ------------------------------------------------------------------ manual decisions
    def approve_release(self, file_id: uuid.UUID, *, reviewer: str, note: str) -> StoredFile:
        if not note or not note.strip():
            raise ReleaseDenied("a review note is required to release a file")
        with self._sessions.begin() as session:
            row = self._lock_quarantined(session, file_id)
            problem = release_problem(row, reviewer)
            if problem:
                raise ReleaseDenied(problem)
            row.review_status = ReviewStatus.RELEASE_APPROVED.value
            row.reviewed_by = reviewer
            row.reviewed_at = datetime.now(UTC)
            row.review_note = note.strip()
            self._event(
                session,
                row,
                EventType.FILE_RELEASE_APPROVED,
                reviewer,
                {"content_sha256": row.content_sha256},
            )
        return self.finish_release(file_id, actor=reviewer)

    def finish_release(
        self, file_id: uuid.UUID, *, actor: str, recovered: bool = False
    ) -> StoredFile:
        """Second half of a release that a reviewer already approved (also used in recovery)."""
        failure: StorageError | None = None
        with self._sessions.begin() as session:
            row = self._lock_quarantined(session, file_id)
            if row.review_status != ReviewStatus.RELEASE_APPROVED.value:
                raise ReleaseDenied("release has not been approved")
            obj_rel = self._layout.object_relpath(file_id)
            obj = self._layout.resolve(obj_rel)
            quarantined = self._layout.quarantine_path(file_id)
            source = quarantined if quarantined.exists() else obj if obj.exists() else None
            if source is None:
                self._store._fail_row(session, row, actor, "file_missing", EventType.FILE_MISSING)
                failure = FileMissing(f"quarantined file for {file_id} is missing")
            else:
                problem = self._store._verify_against_row(source, row)
                if problem:
                    moved = self._layout.move_to_orphaned(source, "integrity")
                    self._store._fail_row(
                        session,
                        row,
                        actor,
                        "integrity_mismatch_before_release",
                        EventType.FILE_INTEGRITY_FAILURE,
                        extra={"problem": problem, "moved_to": moved.name},
                    )
                    failure = FileIntegrityError(problem)
                else:
                    if source != obj:
                        obj.parent.mkdir(parents=True, exist_ok=True)
                        _make_writable(source)
                        os.replace(source, obj)
                        _fsync_dir(obj.parent)
                    _make_read_only(obj)
                    row.storage_path = obj_rel
                    row.review_status = ReviewStatus.RELEASED.value
                    row.quarantine_reason = None
                    row.status = FileStatus.FINAL.value
                    self._event(
                        session,
                        row,
                        EventType.FILE_RELEASED,
                        actor,
                        _hash_details(row)
                        | {"reviewed_by": row.reviewed_by, "recovered": recovered or source == obj},
                    )
                    session.flush()
                    return StoredFile.from_row(row)
        raise failure

    def reject(self, file_id: uuid.UUID, *, reviewer: str, note: str) -> StoredFile:
        if not note or not note.strip():
            raise ReleaseDenied("a review note is required to reject a file")
        with self._sessions.begin() as session:
            row = self._lock_quarantined(session, file_id)
            if row.review_status != ReviewStatus.PENDING.value:
                raise ReleaseDenied(f"file cannot be rejected in review status {row.review_status}")
            row.review_status = ReviewStatus.REJECTED.value
            row.reviewed_by = reviewer
            row.reviewed_at = datetime.now(UTC)
            row.review_note = note.strip()
            self._reject_row(
                session,
                row,
                FileStatus.REJECTED_CONTENT,
                "manual_rejection",
                reviewer,
                {"stage": "manual_review"},
            )
            session.flush()
            return StoredFile.from_row(row)

    def fail_integrity(self, file_id: uuid.UUID, *, actor: str, problem: str) -> None:
        with self._sessions.begin() as session:
            row = self._lock(session, file_id)
            if row.status == FileStatus.QUARANTINED.value:
                self._store._fail_row(
                    session,
                    row,
                    actor,
                    "integrity_failure_in_quarantine",
                    EventType.FILE_INTEGRITY_FAILURE,
                    extra={"problem": problem},
                )

    # ------------------------------------------------------------------ helpers
    def _reject_row(
        self,
        session: Session,
        row: FileObject,
        status: FileStatus,
        reason: str,
        actor: str,
        details: dict,
    ) -> None:
        quarantined = self._layout.quarantine_path(row.file_id)
        if quarantined.exists():
            row.storage_path = self._layout.quarantine_relpath(row.file_id)
        row.status = status.value
        row.rejection_reason = reason
        row.quarantine_reason = reason
        self._event(
            session,
            row,
            EventType.FILE_REJECTED,
            actor,
            {"status": status.value, "reason": reason, "bytes_preserved": True} | details,
        )

    def _event(
        self, session: Session, row: FileObject, event_type: EventType, actor: str, details: dict
    ) -> None:
        append_event(
            session,
            event_type=event_type,
            aggregate_key=f"file:{row.file_id}",
            actor=actor,
            target_type="file",
            target_id=str(row.file_id),
            case_id=row.case_id,
            details=details,
        )

    @staticmethod
    def _lock(session: Session, file_id: uuid.UUID) -> FileObject:
        row = session.get(FileObject, file_id, with_for_update=True)
        if row is None:
            raise FileNotFoundInStore(f"no stored file {file_id}")
        return row

    def _lock_quarantined(self, session: Session, file_id: uuid.UUID) -> FileObject:
        row = self._lock(session, file_id)
        if row.status != FileStatus.QUARANTINED.value:
            raise InvalidFileState(f"file {file_id} is not quarantined (status {row.status})")
        return row


def release_problem(row: FileObject, reviewer: str) -> str | None:
    """Return why ``row`` may not be released by ``reviewer`` (None if allowed)."""
    if row.review_status != ReviewStatus.PENDING.value:
        return f"review status is {row.review_status}"
    if not (row.validation_report or {}).get("passed"):
        return "content validation has not passed"
    if row.scan_status != ScanStatus.CLEAN.value:
        return f"malware scan result is {row.scan_status}, not clean"
    if reviewer == row.created_by:
        return "the uploader cannot release their own file (separation of duties)"
    return None
