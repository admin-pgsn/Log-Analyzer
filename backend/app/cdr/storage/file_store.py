"""Encrypted file store - staging, finalisation and verified streaming (Phase 0 Step 4).

Safeguard 1 (staging / finalisation): the database row is created FIRST (status
``staging``) as an intent record, then bytes are written, then the row is updated. Every
crash point therefore leaves a state that ``app.cdr.storage.reconciliation`` can detect and
resolve. Stored bytes are never deleted: anything unusable is moved to ``orphaned/``.

    stage()      1. INSERT row (staging)                                  [commit]
                 2. encrypt source -> staging/<id>.d3f.part, fsync
                 3. rename .part -> staging/<id>.d3f (atomic), fsync dir
                 4. UPDATE row: size, hashes, key version + event file.staged  [commit]
    finalize()   5. lock row; verify staged file against recorded hashes
                 6. rename staging/<id>.d3f -> objects/<xx>/<id>.d3f (atomic), read-only
                 7. UPDATE row: status final, storage_path + event file.finalized [commit]

Safeguard 3 (verified streaming): ``open_verified`` opens the file ONCE, verifies the whole
file against the recorded hashes (pass 1), then streams from the same open handle (pass 2),
authenticating every chunk before release and re-checking the hashes before the final chunk
is released. A file changed or corrupted at any point is never delivered completely.

Callers never receive encryption keys; only plaintext streams and metadata.
"""

from __future__ import annotations

import hashlib
import os
import stat
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import BinaryIO

from sqlalchemy.orm import Session, sessionmaker

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import HashingReader, hashes_equal
from app.cdr.integrations.ports import KeyProvider, KeyProviderError
from app.cdr.models.file_object import (
    QUARANTINE_REQUIRED_PURPOSES,
    FileObject,
    FilePurpose,
    FileStatus,
)
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.storage.encryption import (
    FORMAT_NAME,
    FileHeader,
    VerificationPin,
    decrypt_stream,
    encrypt_stream,
)
from app.cdr.storage.errors import (
    FileIntegrityError,
    FileMissing,
    FileNotFoundInStore,
    FileTooLarge,
    InvalidFileState,
    StorageError,
    UploadInterrupted,
)

SYSTEM_ACTOR = "system:d3-storage"


@dataclass(frozen=True)
class StoredFile:
    file_id: uuid.UUID
    purpose: str
    status: str
    case_id: str | None
    size_bytes: int | None
    content_sha256: str | None
    ciphertext_sha256: str | None
    key_version: str | None
    storage_path: str | None
    rejection_reason: str | None
    declared_media_type: str | None = None

    @classmethod
    def from_row(cls, row: FileObject) -> StoredFile:
        return cls(
            file_id=row.file_id,
            purpose=row.purpose,
            status=row.status,
            case_id=row.case_id,
            size_bytes=row.size_bytes,
            content_sha256=row.content_sha256,
            ciphertext_sha256=row.ciphertext_sha256,
            key_version=row.key_version,
            storage_path=row.storage_path,
            rejection_reason=row.rejection_reason,
            declared_media_type=row.declared_media_type,
        )


@dataclass(frozen=True)
class StoredHashes:
    content_sha256: str
    ciphertext_sha256: str
    size_bytes: int
    key_version: str


class StoreLayout:
    """Folder layout under the store root. Paths in the database are relative to the root."""

    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.staging = self.root / "staging"
        self.objects = self.root / "objects"
        self.quarantine = self.root / "quarantine"  # used from Step 5
        self.orphaned = self.root / "orphaned"

    def ensure(self) -> None:
        for folder in (self.staging, self.objects, self.quarantine, self.orphaned):
            folder.mkdir(parents=True, exist_ok=True)

    def part_path(self, file_id: uuid.UUID) -> Path:
        return self.staging / f"{file_id}.d3f.part"

    def staged_path(self, file_id: uuid.UUID) -> Path:
        return self.staging / f"{file_id}.d3f"

    @staticmethod
    def object_relpath(file_id: uuid.UUID) -> str:
        return f"objects/{file_id.hex[:2]}/{file_id}.d3f"

    @staticmethod
    def quarantine_relpath(file_id: uuid.UUID) -> str:
        return f"quarantine/{file_id}.d3f"

    def quarantine_path(self, file_id: uuid.UUID) -> Path:
        return self.root / self.quarantine_relpath(file_id)

    def resolve(self, relpath: str) -> Path:
        path = (self.root / relpath).resolve()
        if self.root not in path.parents:
            raise StorageError("storage path escapes the store root")
        return path

    def move_to_orphaned(self, path: Path, reason: str) -> Path:
        """Move (never delete) an unusable file to orphaned/ for investigation."""
        stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
        target = self.orphaned / f"{stamp}-{reason}-{path.name}"
        _make_writable(path)
        os.replace(path, target)
        _make_read_only(target)
        _fsync_dir(self.orphaned)
        return target


class VerifiedDownload:
    """A fully verified stored file, streamed from the same open handle that was verified.

    Pinned to the verified version: the stream refuses any header or encrypted record that
    differs from what pass 1 observed (before decrypting or releasing it), checks that the
    open file's size is unchanged, and withholds the final chunk until whole-file hashes are
    re-verified.
    """

    def __init__(
        self,
        store: FileStore,
        info: StoredFile,
        handle: BinaryIO,
        actor: str,
        pin: VerificationPin,
        size_on_open: int,
        stage: str = "download_stream",
    ) -> None:
        self.info = info
        self._store = store
        self._handle = handle
        self._actor = actor
        self._pin = pin
        self._size_on_open = size_on_open
        self._stage = stage
        self._started = False

    @property
    def fileno(self) -> int:
        return self._handle.fileno()

    def _check_size(self) -> None:
        if os.fstat(self._handle.fileno()).st_size != self._size_on_open:
            raise FileIntegrityError("file size changed between verification and streaming")

    def iter_chunks(self) -> Iterator[bytes]:
        if self._started:
            raise InvalidFileState("a verified download can only be streamed once")
        self._started = True
        reader = HashingReader(self._handle)
        plain = hashlib.sha256()
        held: bytes | None = None
        try:
            self._check_size()
            for chunk in decrypt_stream(
                reader,
                expected_file_id=self.info.file_id,
                key_provider=self._store.key_provider,
                pinned_to=self._pin,
            ):
                plain.update(chunk)
                if held is not None:
                    yield held
                held = chunk
            self._check_size()
            if not (
                hashes_equal(plain.hexdigest(), self.info.content_sha256 or "")
                and hashes_equal(reader.hexdigest(), self.info.ciphertext_sha256 or "")
            ):
                raise FileIntegrityError("stored file changed during download")
            if held:
                yield held  # the final chunk is released only after whole-file verification
        except FileIntegrityError as exc:
            self._store.record_integrity_failure(
                self.info.file_id, self._actor, stage=self._stage, reason=str(exc)
            )
            raise
        finally:
            self._handle.close()

    def close(self) -> None:
        self._handle.close()

    def __enter__(self) -> VerifiedDownload:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


class FileStore:
    def __init__(
        self,
        session_factory: sessionmaker[Session],
        key_provider: KeyProvider,
        root: Path,
        *,
        chunk_bytes: int,
        max_bytes: int,
    ) -> None:
        self._sessions = session_factory
        self.key_provider = key_provider
        self.layout = StoreLayout(root)
        self.layout.ensure()
        self._chunk_bytes = chunk_bytes
        self._max_bytes = max_bytes

    # ------------------------------------------------------------------ staging
    def stage(
        self,
        source: Iterable[bytes],
        *,
        purpose: FilePurpose,
        created_by: str,
        case_id: str | None = None,
        original_file_name: str | None = None,
        declared_media_type: str | None = None,
        max_bytes: int | None = None,
    ) -> StoredFile:
        """Encrypt and stage ``source``. ``max_bytes`` may only lower the store-wide limit."""
        limit = self._max_bytes if max_bytes is None else min(max_bytes, self._max_bytes)
        file_id = uuid.uuid4()
        with self._sessions.begin() as session:
            session.add(
                FileObject(
                    file_id=file_id,
                    purpose=purpose.value,
                    status=FileStatus.STAGING.value,
                    case_id=case_id,
                    original_file_name=original_file_name,
                    declared_media_type=declared_media_type,
                    created_by=created_by,
                )
            )

        part, staged = self.layout.part_path(file_id), self.layout.staged_path(file_id)
        try:
            with open(part, "xb") as handle:
                result = encrypt_stream(
                    source,
                    handle,
                    file_id=file_id,
                    key_provider=self.key_provider,
                    chunk_size=self._chunk_bytes,
                    max_bytes=limit,
                )
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(part, staged)
            _fsync_dir(self.layout.staging)
        except FileTooLarge:
            self._fail_upload(file_id, part, created_by, case_id, "size_limit_exceeded")
            raise
        except KeyProviderError:
            self._fail_upload(file_id, part, created_by, case_id, "key_provider_error")
            raise
        except Exception as exc:
            self._fail_upload(file_id, part, created_by, case_id, "upload_interrupted")
            raise UploadInterrupted("the upload stream failed before completion") from exc

        with self._sessions.begin() as session:
            row = session.get(FileObject, file_id, with_for_update=True)
            row.size_bytes = result.size_bytes
            row.content_sha256 = result.content_sha256
            row.ciphertext_sha256 = result.ciphertext_sha256
            row.key_version = result.key_version
            row.encryption_format = FORMAT_NAME
            append_event(
                session,
                event_type=EventType.FILE_STAGED,
                aggregate_key=f"file:{file_id}",
                actor=created_by,
                target_type="file",
                target_id=str(file_id),
                case_id=case_id,
                details=_hash_details(row),
            )
            session.flush()
            return StoredFile.from_row(row)

    # ------------------------------------------------------------------ finalisation
    def finalize(self, file_id: uuid.UUID, *, actor: str) -> StoredFile:
        failure: StorageError | None = None
        with self._sessions.begin() as session:
            row = session.get(FileObject, file_id, with_for_update=True)
            if row is None:
                raise FileNotFoundInStore(f"no stored file {file_id}")
            if row.status != FileStatus.STAGING.value or row.content_sha256 is None:
                raise InvalidFileState(
                    f"file {file_id} cannot be finalised from status {row.status}"
                )
            if row.purpose in QUARANTINE_REQUIRED_PURPOSES:
                raise InvalidFileState(
                    "uploaded files must pass quarantine and manual release (Step 5 policy)"
                )
            staged = self.layout.staged_path(file_id)
            obj_rel = self.layout.object_relpath(file_id)
            obj = self.layout.resolve(obj_rel)
            source = staged if staged.exists() else obj if obj.exists() else None

            if source is None:
                self._fail_row(session, row, actor, "file_missing", EventType.FILE_MISSING)
                failure = FileMissing(f"staged file for {file_id} is missing")
            else:
                problem = self._verify_against_row(source, row)
                if problem:
                    moved = self.layout.move_to_orphaned(source, "integrity")
                    self._fail_row(
                        session,
                        row,
                        actor,
                        "integrity_mismatch_before_finalization",
                        EventType.FILE_INTEGRITY_FAILURE,
                        extra={"problem": problem, "moved_to": moved.name},
                    )
                    failure = FileIntegrityError(problem)
                else:
                    self._complete_finalization(session, row, source, obj, obj_rel, actor)
                    return StoredFile.from_row(row)
        raise failure

    def _complete_finalization(
        self,
        session: Session,
        row: FileObject,
        source: Path,
        obj: Path,
        obj_rel: str,
        actor: str,
        *,
        recovered: bool = False,
    ) -> None:
        if source != obj:
            obj.parent.mkdir(parents=True, exist_ok=True)
            os.replace(source, obj)
            _fsync_dir(obj.parent)
        _make_read_only(obj)
        row.storage_path = obj_rel
        row.status = FileStatus.FINAL.value
        details = _hash_details(row) | {"recovered": recovered or source == obj}
        append_event(
            session,
            event_type=EventType.FILE_FINALIZED,
            aggregate_key=f"file:{row.file_id}",
            actor=actor,
            target_type="file",
            target_id=str(row.file_id),
            case_id=row.case_id,
            details=details,
        )
        session.flush()

    # ------------------------------------------------------------------ reading
    def get(self, file_id: uuid.UUID) -> StoredFile:
        with self._sessions() as session:
            row = session.get(FileObject, file_id)
            if row is None:
                raise FileNotFoundInStore(f"no stored file {file_id}")
            return StoredFile.from_row(row)

    def open_verified(self, file_id: uuid.UUID, *, actor: str) -> VerifiedDownload:
        """Verified read of a FINAL file (the only kind that may be released)."""
        info = self.get(file_id)
        if info.status != FileStatus.FINAL.value or not info.storage_path:
            raise InvalidFileState(f"file {file_id} is not final (status {info.status})")
        return self._open_pinned(info, self.layout.resolve(info.storage_path), actor, "download")

    def open_quarantined(self, file_id: uuid.UUID, *, actor: str) -> VerifiedDownload:
        """Verified read of a QUARANTINED file, for internal validation and scanning only.

        Never pass this stream to users: quarantined files are not released evidence.
        """
        info = self.get(file_id)
        if info.status != FileStatus.QUARANTINED.value:
            raise InvalidFileState(f"file {file_id} is not quarantined (status {info.status})")
        return self._open_pinned(info, self.layout.quarantine_path(file_id), actor, "inspection")

    def _open_pinned(
        self, info: StoredFile, path: Path, actor: str, purpose: str
    ) -> VerifiedDownload:
        try:
            handle = open(path, "rb")  # noqa: SIM115 - closed by VerifiedDownload
        except FileNotFoundError:
            self._record_read_failure(info, actor, EventType.FILE_MISSING, "stored file missing")
            raise FileMissing(f"stored file for {info.file_id} is missing") from None
        pin = VerificationPin()
        try:
            size_on_open = os.fstat(handle.fileno()).st_size
            hashes = self._hash_handle(handle, info.file_id, pin=pin)
            problem = _compare(hashes, info.content_sha256, info.ciphertext_sha256)
            if problem:
                raise FileIntegrityError(problem)
        except FileIntegrityError as exc:
            handle.close()
            self.record_integrity_failure(
                info.file_id, actor, stage=f"{purpose}_precheck", reason=str(exc)
            )
            raise
        handle.seek(0)
        return VerifiedDownload(
            self, info, handle, actor, pin, size_on_open, stage=f"{purpose}_stream"
        )

    def hash_stored_file(self, path: Path, file_id: uuid.UUID) -> StoredHashes:
        """Decrypt-verify a stored file completely and return its hashes."""
        with open(path, "rb") as handle:
            return self._hash_handle(handle, file_id)

    def _hash_handle(
        self, handle: BinaryIO, file_id: uuid.UUID, pin: VerificationPin | None = None
    ) -> StoredHashes:
        start = handle.tell()
        header, _ = FileHeader.read_from(handle)
        handle.seek(start)
        reader = HashingReader(handle)
        plain = hashlib.sha256()
        size = 0
        for chunk in decrypt_stream(
            reader, expected_file_id=file_id, key_provider=self.key_provider, record_into=pin
        ):
            plain.update(chunk)
            size += len(chunk)
        return StoredHashes(plain.hexdigest(), reader.hexdigest(), size, header.key_version)

    def _verify_against_row(self, path: Path, row: FileObject) -> str | None:
        try:
            hashes = self.hash_stored_file(path, row.file_id)
        except FileIntegrityError as exc:
            return str(exc)
        return _compare(hashes, row.content_sha256, row.ciphertext_sha256)

    # ------------------------------------------------------------------ failures / events
    def record_integrity_failure(
        self, file_id: uuid.UUID, actor: str, *, stage: str, reason: str
    ) -> None:
        with self._sessions.begin() as session:
            row = session.get(FileObject, file_id)
            append_event(
                session,
                event_type=EventType.FILE_INTEGRITY_FAILURE,
                aggregate_key=f"file:{file_id}",
                actor=actor,
                target_type="file",
                target_id=str(file_id),
                case_id=row.case_id if row else None,
                details={"stage": stage, "reason": reason, "severity": "critical"},
            )

    def _record_read_failure(
        self, info: StoredFile, actor: str, event_type: EventType, reason: str
    ) -> None:
        with self._sessions.begin() as session:
            append_event(
                session,
                event_type=event_type,
                aggregate_key=f"file:{info.file_id}",
                actor=actor,
                target_type="file",
                target_id=str(info.file_id),
                case_id=info.case_id,
                details={"reason": reason, "severity": "critical"},
            )

    def _fail_upload(
        self,
        file_id: uuid.UUID,
        part: Path,
        actor: str,
        case_id: str | None,
        reason: str,
    ) -> None:
        bytes_written = part.stat().st_size if part.exists() else 0
        moved = self.layout.move_to_orphaned(part, reason).name if part.exists() else None
        with self._sessions.begin() as session:
            row = session.get(FileObject, file_id, with_for_update=True)
            self._fail_row(
                session,
                row,
                actor,
                reason,
                EventType.FILE_FAILED,
                extra={"partial_bytes_written": bytes_written, "moved_to": moved},
            )

    def _fail_row(
        self,
        session: Session,
        row: FileObject,
        actor: str,
        reason: str,
        event_type: EventType,
        extra: dict | None = None,
    ) -> None:
        row.status = FileStatus.FAILED.value
        row.rejection_reason = reason
        append_event(
            session,
            event_type=event_type,
            aggregate_key=f"file:{row.file_id}",
            actor=actor,
            target_type="file",
            target_id=str(row.file_id),
            case_id=row.case_id,
            details={"reason": reason} | (extra or {}),
        )
        session.flush()

    @property
    def sessions(self) -> sessionmaker[Session]:
        return self._sessions


def build_file_store(
    settings: Settings, session_factory: sessionmaker[Session], key_provider: KeyProvider
) -> FileStore:
    if not settings.file_store_root:
        raise StorageError("D3_FILE_STORE_ROOT is not configured")
    return FileStore(
        session_factory,
        key_provider,
        Path(settings.file_store_root),
        chunk_bytes=settings.file_chunk_bytes,
        max_bytes=settings.file_max_bytes,
    )


# ---------------------------------------------------------------------- helpers
def _hash_details(row: FileObject) -> dict:
    # Never include the original file name (it may contain identifiers) or any content.
    return {
        "purpose": row.purpose,
        "size_bytes": row.size_bytes,
        "content_sha256": row.content_sha256,
        "ciphertext_sha256": row.ciphertext_sha256,
        "key_version": row.key_version,
        "encryption_format": row.encryption_format,
    }


def _compare(hashes: StoredHashes, content: str | None, ciphertext: str | None) -> str | None:
    if not hashes_equal(hashes.content_sha256, content or ""):
        return "plaintext SHA-256 does not match the recorded value"
    if not hashes_equal(hashes.ciphertext_sha256, ciphertext or ""):
        return "ciphertext SHA-256 does not match the recorded value"
    return None


def _make_read_only(path: Path) -> None:
    os.chmod(path, stat.S_IREAD)


def _make_writable(path: Path) -> None:
    os.chmod(path, stat.S_IREAD | stat.S_IWRITE)


def _fsync_dir(path: Path) -> None:
    """Persist a rename on POSIX. Windows does not support opening directories for fsync."""
    if os.name == "nt":
        return
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
