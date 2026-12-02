"""Storage / database reconciliation (Phase 0 safeguard 1).

Detects and resolves every state an interrupted ``stage()`` or ``finalize()`` can leave
behind. Rules:

* never delete stored bytes - unusable files are moved to ``orphaned/``;
* never change a terminal (final/failed/rejected) row - problems are reported and evented;
* only touch ``staging`` rows older than ``stale_after`` (in-flight uploads are left alone);
* only one reconciliation runs at a time (PostgreSQL advisory lock);
* every action is recorded as an outbox event and as a finding in the returned report.

Finding codes (situation -> action):

* STAGING_RECOVERED - staging row without hashes, complete staged file -> verify, record hashes
* ABANDONED_UPLOAD - staging row without hashes, partial/no file -> move partial, fail row
* FINALIZATION_COMPLETED - staging row, file already in objects/ -> verify, set final
* STALE_STAGED - complete staged file awaiting finalisation -> report only
* FILE_MISSING - staging row with hashes, no file anywhere -> fail row (critical)
* RECOVERY_INTEGRITY_FAILURE - recovered file does not verify -> move, fail row (critical)
* FINAL_OBJECT_MISSING - final row, object file missing -> report + event (critical)
* FINAL_OBJECT_CORRUPTED - final row fails verification (deep mode) -> report + event (critical)
* ORPHAN_FILE_MOVED - file on disk without a matching row/state -> move to orphaned
* QUARANTINE_COMPLETED - upload already moved to quarantine/, row still staging -> quarantined
* QUARANTINE_RECOVERED - stale complete upload in staging -> move into quarantine (never final)
* RELEASE_COMPLETED - reviewer-approved release interrupted -> verify, complete release
* QUARANTINE_AWAITING_ACTION - stale quarantined file (incomplete scan or awaiting release)
  -> report only; quarantined files are NEVER released automatically
"""

from __future__ import annotations

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.cdr.models.file_object import (
    QUARANTINE_REQUIRED_PURPOSES,
    TERMINAL_FILE_STATUSES,
    FileObject,
    FileStatus,
    ReviewStatus,
    ScanStatus,
)
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.storage.encryption import FORMAT_NAME
from app.cdr.storage.errors import (
    FileIntegrityError,
    FileMissing,
    InvalidFileState,
    ReconciliationAlreadyRunning,
    ReleaseDenied,
)
from app.cdr.storage.file_store import FileStore, _make_writable
from app.cdr.storage.quarantine import QuarantineStore

RECONCILIATION_ACTOR = "system:d3-storage-reconciliation"
ADVISORY_LOCK_KEY = 0x4433_4652  # "D3FR"
# Rows whose bytes must remain present: final objects and rejected uploads (evidence kept).
PRESERVED_STATUSES = (
    FileStatus.FINAL.value,
    FileStatus.REJECTED_CONTENT.value,
    FileStatus.REJECTED_MALWARE.value,
)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    CRITICAL = "critical"


class FindingCode(StrEnum):
    STAGING_RECOVERED = "STAGING_RECOVERED"
    ABANDONED_UPLOAD = "ABANDONED_UPLOAD"
    FINALIZATION_COMPLETED = "FINALIZATION_COMPLETED"
    STALE_STAGED = "STALE_STAGED"
    FILE_MISSING = "FILE_MISSING"
    RECOVERY_INTEGRITY_FAILURE = "RECOVERY_INTEGRITY_FAILURE"
    FINAL_OBJECT_MISSING = "FINAL_OBJECT_MISSING"
    FINAL_OBJECT_CORRUPTED = "FINAL_OBJECT_CORRUPTED"
    ORPHAN_FILE_MOVED = "ORPHAN_FILE_MOVED"
    QUARANTINE_COMPLETED = "QUARANTINE_COMPLETED"  # Step 5
    QUARANTINE_RECOVERED = "QUARANTINE_RECOVERED"  # Step 5
    RELEASE_COMPLETED = "RELEASE_COMPLETED"  # Step 5
    QUARANTINE_AWAITING_ACTION = "QUARANTINE_AWAITING_ACTION"  # Step 5


@dataclass(frozen=True)
class Finding:
    code: FindingCode
    severity: Severity
    file_id: uuid.UUID | None
    detail: str
    moved_to: str | None = None


@dataclass
class ReconciliationReport:
    started_at: datetime
    finished_at: datetime | None = None
    deep: bool = False
    findings: list[Finding] = field(default_factory=list)

    def counts(self) -> dict[str, int]:
        return dict(Counter(f.code.value for f in self.findings))

    def for_file(self, file_id: uuid.UUID) -> list[Finding]:
        return [f for f in self.findings if f.file_id == file_id]

    @property
    def critical(self) -> list[Finding]:
        return [f for f in self.findings if f.severity is Severity.CRITICAL]


class StorageReconciler:
    def __init__(self, store: FileStore) -> None:
        self._store = store
        self._layout = store.layout
        self._sessions = store.sessions

    def run(self, *, stale_after: timedelta, deep: bool = False) -> ReconciliationReport:
        report = ReconciliationReport(started_at=datetime.now(UTC), deep=deep)
        with self._sessions() as lock_session:
            if not lock_session.scalar(select(func.pg_try_advisory_lock(ADVISORY_LOCK_KEY))):
                raise ReconciliationAlreadyRunning("another storage reconciliation is running")
            try:
                handled: set[Path] = set()
                self._reconcile_staging(report, stale_after, handled)
                self._reconcile_quarantined(report, stale_after, handled)
                self._reconcile_final(report, deep)
                self._scan_disk(report, handled)
                report.finished_at = datetime.now(UTC)
                with self._sessions.begin() as session:
                    append_event(
                        session,
                        event_type=EventType.STORAGE_RECONCILIATION,
                        aggregate_key="storage:reconciliation",
                        actor=RECONCILIATION_ACTOR,
                        target_type="storage",
                        target_id="d3-file-store",
                        details={"deep": deep, "counts": report.counts()},
                    )
            finally:
                lock_session.scalar(select(func.pg_advisory_unlock(ADVISORY_LOCK_KEY)))
        return report

    # ------------------------------------------------------------------ staging rows
    def _stale_staging_ids(self, stale_after: timedelta) -> list[uuid.UUID]:
        with self._sessions() as session:
            return list(
                session.scalars(
                    select(FileObject.file_id)
                    .where(FileObject.status == FileStatus.STAGING.value)
                    .where(FileObject.created_at <= func.now() - stale_after)
                    .order_by(FileObject.created_at)
                )
            )

    def _reconcile_staging(
        self, report: ReconciliationReport, stale_after: timedelta, handled: set[Path]
    ) -> None:
        for file_id in self._stale_staging_ids(stale_after):
            with self._sessions.begin() as session:
                row = session.execute(
                    select(FileObject)
                    .where(FileObject.file_id == file_id)
                    .with_for_update(skip_locked=True)
                ).scalar_one_or_none()
                if row is None or row.status != FileStatus.STAGING.value:
                    continue  # locked by a concurrent finalisation, or already resolved
                finding = self._resolve_staging_row(session, row, handled)
            report.findings.append(finding)

    def _resolve_staging_row(
        self, session: Session, row: FileObject, handled: set[Path]
    ) -> Finding:
        part = self._layout.part_path(row.file_id)
        staged = self._layout.staged_path(row.file_id)
        obj_rel = self._layout.object_relpath(row.file_id)
        obj = self._layout.resolve(obj_rel)
        handled.update({part, staged, obj, self._layout.quarantine_path(row.file_id)})

        if row.content_sha256 is None:
            if staged.exists():
                return self._recover_staged_hashes(session, row, staged)
            moved = self._layout.move_to_orphaned(part, "abandoned").name if part.exists() else None
            self._store._fail_row(  # noqa: SLF001 - same package
                session,
                row,
                RECONCILIATION_ACTOR,
                "abandoned_upload",
                EventType.FILE_FAILED,
                extra={"moved_to": moved},
            )
            return Finding(
                FindingCode.ABANDONED_UPLOAD,
                Severity.WARNING,
                row.file_id,
                "upload never completed",
                moved,
            )

        if row.purpose in QUARANTINE_REQUIRED_PURPOSES:
            return self._resolve_upload_staging(session, row, staged, obj)

        if obj.exists():
            problem = self._store._verify_against_row(obj, row)  # noqa: SLF001
            if problem:
                return self._recovery_failure(session, row, obj, problem)
            self._store._complete_finalization(  # noqa: SLF001
                session, row, obj, obj, obj_rel, RECONCILIATION_ACTOR, recovered=True
            )
            return Finding(
                FindingCode.FINALIZATION_COMPLETED,
                Severity.INFO,
                row.file_id,
                "interrupted finalisation completed after verification",
            )
        if staged.exists():
            return Finding(
                FindingCode.STALE_STAGED,
                Severity.WARNING,
                row.file_id,
                "complete staged file awaiting finalisation",
            )
        self._store._fail_row(  # noqa: SLF001
            session,
            row,
            RECONCILIATION_ACTOR,
            "file_missing",
            EventType.FILE_MISSING,
            extra={"severity": "critical"},
        )
        return Finding(
            FindingCode.FILE_MISSING,
            Severity.CRITICAL,
            row.file_id,
            "recorded file is missing from staging and objects",
        )

    def _resolve_upload_staging(
        self, session: Session, row: FileObject, staged: Path, obj: Path
    ) -> Finding:
        """Uploads never go straight to objects/: complete or recover their quarantine."""
        target = self._layout.quarantine_path(row.file_id)
        source = next((p for p in (target, staged, obj) if p.exists()), None)
        if source is None:
            self._store._fail_row(  # noqa: SLF001
                session,
                row,
                RECONCILIATION_ACTOR,
                "file_missing",
                EventType.FILE_MISSING,
                extra={"severity": "critical"},
            )
            return Finding(
                FindingCode.FILE_MISSING,
                Severity.CRITICAL,
                row.file_id,
                "recorded upload is missing from staging and quarantine",
            )
        problem = self._store._verify_against_row(source, row)  # noqa: SLF001
        if problem:
            return self._recovery_failure(session, row, source, problem)
        _make_writable(source)
        QuarantineStore(self._store).complete_quarantine(
            session,
            row,
            source,
            RECONCILIATION_ACTOR,
            "awaiting_validation" if source == target else "recovered_awaiting_validation",
        )
        code = (
            FindingCode.QUARANTINE_COMPLETED
            if source == target
            else FindingCode.QUARANTINE_RECOVERED
        )
        return Finding(
            code,
            Severity.INFO,
            row.file_id,
            "upload placed in quarantine; validation and scan still required",
        )

    # ------------------------------------------------------------------ quarantined rows
    def _reconcile_quarantined(
        self, report: ReconciliationReport, stale_after: timedelta, handled: set[Path]
    ) -> None:
        with self._sessions() as session:
            rows = list(
                session.execute(
                    select(
                        FileObject.file_id,
                        FileObject.review_status,
                        FileObject.scan_status,
                        FileObject.validation_report,
                        FileObject.status_changed_at <= func.now() - stale_after,
                    ).where(FileObject.status == FileStatus.QUARANTINED.value)
                )
            )
        quarantine = QuarantineStore(self._store)
        for file_id, review_status, scan_status, validation, stale in rows:
            q_path = self._layout.quarantine_path(file_id)
            obj = self._layout.resolve(self._layout.object_relpath(file_id))
            if q_path in handled:
                continue  # already resolved by the staging pass of this run
            handled.update({q_path, obj})
            if review_status == ReviewStatus.RELEASE_APPROVED.value:
                try:
                    quarantine.finish_release(file_id, actor=RECONCILIATION_ACTOR, recovered=True)
                    report.findings.append(
                        Finding(
                            FindingCode.RELEASE_COMPLETED,
                            Severity.INFO,
                            file_id,
                            "approved release completed after verification",
                        )
                    )
                except (FileMissing, FileIntegrityError) as exc:
                    report.findings.append(
                        Finding(
                            FindingCode.RECOVERY_INTEGRITY_FAILURE,
                            Severity.CRITICAL,
                            file_id,
                            str(exc),
                        )
                    )
                except (InvalidFileState, ReleaseDenied):
                    pass  # changed concurrently
                continue
            if not q_path.exists():
                with self._sessions.begin() as session:
                    row = session.execute(
                        select(FileObject)
                        .where(FileObject.file_id == file_id)
                        .with_for_update(skip_locked=True)
                    ).scalar_one_or_none()
                    if row is None or row.status != FileStatus.QUARANTINED.value:
                        continue
                    self._store._fail_row(  # noqa: SLF001
                        session,
                        row,
                        RECONCILIATION_ACTOR,
                        "file_missing",
                        EventType.FILE_MISSING,
                        extra={"severity": "critical"},
                    )
                report.findings.append(
                    Finding(
                        FindingCode.FILE_MISSING,
                        Severity.CRITICAL,
                        file_id,
                        "quarantined file is missing",
                    )
                )
                continue
            if stale:
                incomplete = validation is None or scan_status != ScanStatus.CLEAN.value
                report.findings.append(
                    Finding(
                        FindingCode.QUARANTINE_AWAITING_ACTION,
                        Severity.WARNING if incomplete else Severity.INFO,
                        file_id,
                        f"validation/scan incomplete (scan {scan_status}); run intake processing"
                        if incomplete
                        else "clean and validated; awaiting manual release",
                    )
                )

    def _recover_staged_hashes(self, session: Session, row: FileObject, staged: Path) -> Finding:
        try:
            hashes = self._store.hash_stored_file(staged, row.file_id)
        except FileIntegrityError as exc:
            return self._recovery_failure(session, row, staged, str(exc))
        row.size_bytes = hashes.size_bytes
        row.content_sha256 = hashes.content_sha256
        row.ciphertext_sha256 = hashes.ciphertext_sha256
        row.key_version = hashes.key_version
        row.encryption_format = FORMAT_NAME
        append_event(
            session,
            event_type=EventType.FILE_STAGED,
            aggregate_key=f"file:{row.file_id}",
            actor=RECONCILIATION_ACTOR,
            target_type="file",
            target_id=str(row.file_id),
            case_id=row.case_id,
            details={
                "recovered": True,
                "size_bytes": hashes.size_bytes,
                "content_sha256": hashes.content_sha256,
                "ciphertext_sha256": hashes.ciphertext_sha256,
                "key_version": hashes.key_version,
            },
        )
        return Finding(
            FindingCode.STAGING_RECOVERED,
            Severity.INFO,
            row.file_id,
            "authenticated staged file found; hashes recorded",
        )

    def _recovery_failure(
        self, session: Session, row: FileObject, path: Path, problem: str
    ) -> Finding:
        moved = self._layout.move_to_orphaned(path, "integrity").name
        self._store._fail_row(  # noqa: SLF001
            session,
            row,
            RECONCILIATION_ACTOR,
            "integrity_mismatch_on_recovery",
            EventType.FILE_INTEGRITY_FAILURE,
            extra={"problem": problem, "moved_to": moved, "severity": "critical"},
        )
        return Finding(
            FindingCode.RECOVERY_INTEGRITY_FAILURE, Severity.CRITICAL, row.file_id, problem, moved
        )

    # ------------------------------------------------------------------ final rows
    def _reconcile_final(self, report: ReconciliationReport, deep: bool) -> None:
        with self._sessions() as session:
            rows = list(
                session.execute(
                    select(
                        FileObject.file_id,
                        FileObject.storage_path,
                        FileObject.content_sha256,
                        FileObject.ciphertext_sha256,
                        FileObject.status,
                    )
                    .where(FileObject.status.in_(PRESERVED_STATUSES))
                    .where(FileObject.storage_path.is_not(None))
                )
            )
        for file_id, storage_path, content, ciphertext, status in rows:
            path = self._layout.resolve(storage_path)
            if not path.exists():
                reason = f"preserved file missing (status {status})"
                self._event(file_id, EventType.FILE_MISSING, reason)
                report.findings.append(
                    Finding(FindingCode.FINAL_OBJECT_MISSING, Severity.CRITICAL, file_id, reason)
                )
                continue
            if deep:
                try:
                    hashes = self._store.hash_stored_file(path, file_id)
                    ok = hashes.content_sha256 == content and hashes.ciphertext_sha256 == ciphertext
                    problem = None if ok else "stored hashes do not match recorded values"
                except FileIntegrityError as exc:
                    problem = str(exc)
                if problem:
                    self._event(file_id, EventType.FILE_INTEGRITY_FAILURE, problem)
                    report.findings.append(
                        Finding(
                            FindingCode.FINAL_OBJECT_CORRUPTED, Severity.CRITICAL, file_id, problem
                        )
                    )

    def _event(self, file_id: uuid.UUID, event_type: EventType, reason: str) -> None:
        with self._sessions.begin() as session:
            append_event(
                session,
                event_type=event_type,
                aggregate_key=f"file:{file_id}",
                actor=RECONCILIATION_ACTOR,
                target_type="file",
                target_id=str(file_id),
                details={"reason": reason, "severity": "critical", "stage": "reconciliation"},
            )

    # ------------------------------------------------------------------ disk scan
    def _scan_disk(self, report: ReconciliationReport, handled: set[Path]) -> None:
        candidates = [
            *self._layout.objects.glob("*/*"),
            *(p for p in self._layout.staging.iterdir() if p.is_file()),
            *(p for p in self._layout.quarantine.iterdir() if p.is_file()),
        ]
        for path in candidates:
            if path in handled or not path.exists():
                continue
            file_id = _file_id_from_name(path.name)
            reason = self._orphan_reason(path, file_id)
            if reason is None:
                continue
            moved = self._layout.move_to_orphaned(path, "orphan").name
            if file_id is not None:
                self._event_orphan(file_id, reason, moved)
            report.findings.append(
                Finding(FindingCode.ORPHAN_FILE_MOVED, Severity.WARNING, file_id, reason, moved)
            )

    def _orphan_reason(self, path: Path, file_id: uuid.UUID | None) -> str | None:
        if file_id is None:
            return "unrecognised file name"
        with self._sessions() as session:
            row = session.execute(
                select(FileObject.status, FileObject.storage_path).where(
                    FileObject.file_id == file_id
                )
            ).one_or_none()
        if row is None:
            return "no database record"
        status, storage_path = row
        in_objects = self._layout.objects in path.parents
        in_quarantine = self._layout.quarantine in path.parents
        if status == FileStatus.STAGING.value:
            return None  # in-flight (stale staging rows were handled above)
        if in_quarantine and status == FileStatus.QUARANTINED.value:
            return None
        if (
            storage_path
            and status in PRESERVED_STATUSES
            and self._layout.resolve(storage_path) == path
        ):
            return None  # final object, or rejected upload preserved in quarantine/
        if in_objects and status == FileStatus.FINAL.value:
            return "unexpected object path"
        if status in TERMINAL_FILE_STATUSES:
            return f"leftover file for {status} record"
        return None

    def _event_orphan(self, file_id: uuid.UUID, reason: str, moved: str) -> None:
        with self._sessions.begin() as session:
            append_event(
                session,
                event_type=EventType.FILE_ORPHAN_QUARANTINED,
                aggregate_key=f"file:{file_id}",
                actor=RECONCILIATION_ACTOR,
                target_type="file",
                target_id=str(file_id),
                details={"reason": reason, "moved_to": moved},
            )


def _file_id_from_name(name: str) -> uuid.UUID | None:
    stem = name.removesuffix(".part").removesuffix(".d3f")
    try:
        return uuid.UUID(stem)
    except ValueError:
        return None
