"""Evidence intake: accept uploaded files for one case as one import batch.

The whole request is atomic. Either every file is preserved, hashed, recorded and
given its initial custody events, or nothing is kept (stored files are removed and
the transaction is rolled back).

Parsing and duplicate handling are NOT done here: the batch stays `pending` and the
files stay `received` (open decisions #9, #11 and #28).
"""

import logging
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import PurePath
from typing import Any, BinaryIO

from sqlalchemy.orm import Session

from app.cdr.core.config import Settings
from app.cdr.db.session import APPLICATION_NAME
from app.cdr.models import CustodyEvent, ImportBatch, SourceFile
from app.cdr.models.enums import ActorType, CustodyEventType
from app.cdr.security.auth import Principal
from app.cdr.services.custody_service import CustodyChain
from app.cdr.services.evidence_service import (
    EvidenceStorageError,
    FileTooLargeError,
    LocalEvidenceStore,
)
from app.cdr.utils.file_types import detect_media_type, is_xlsx_package

logger = logging.getLogger(__name__)

MAX_CASE_ID_LENGTH = 200
MAX_FILENAME_LENGTH = 255
MAX_MEDIA_TYPE_LENGTH = 255
MAX_OPERATOR_LENGTH = 100


@dataclass(frozen=True)
class IncomingFile:
    filename: str
    content_type: str | None
    stream: BinaryIO


class UploadRejected(Exception):
    """The request is invalid; nothing has been kept."""

    def __init__(
        self, status_code: int, code: str, message: str, filename: str | None = None
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.filename = filename

    def as_detail(self) -> dict[str, Any]:
        detail: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.filename is not None:
            detail["filename"] = self.filename
        return detail


def _has_control_characters(value: str) -> bool:
    return any(unicodedata.category(ch) == "Cc" for ch in value)


def _validate_case_id(case_id: str) -> None:
    # No `cases` table exists yet (#22), so only the form of the value is checked.
    if not case_id or case_id != case_id.strip():
        raise UploadRejected(
            422, "INVALID_CASE_ID", "case_id must be non-empty with no surrounding spaces."
        )
    if len(case_id) > MAX_CASE_ID_LENGTH or _has_control_characters(case_id):
        raise UploadRejected(422, "INVALID_CASE_ID", "case_id is too long or has control characters.")


def validate_filename(name: str) -> None:
    if not name or len(name) > MAX_FILENAME_LENGTH or _has_control_characters(name):
        raise UploadRejected(
            422, "INVALID_FILENAME", "Filename is missing, too long or has control characters.",
            name or None,
        )


def validate_operator(operator: str | None) -> str | None:
    """Declared source operator: free text (no shared operator list yet), trimmed."""
    if operator is None or not operator.strip():
        return None
    value = operator.strip()
    if len(value) > MAX_OPERATOR_LENGTH or _has_control_characters(value):
        raise UploadRejected(422, "INVALID_OPERATOR", "Operator is too long or has control characters.")
    return value


def validate_format_override(fmt: str | None, settings: Settings) -> str | None:
    """None/'auto' = read each file by its extension; otherwise one allowed format."""
    if fmt is None or fmt.strip().lower() in ("", "auto"):
        return None
    value = fmt.strip().lower()
    if value not in settings.allowed_extensions:
        raise UploadRejected(
            422, "INVALID_FORMAT_OVERRIDE",
            f"Format must be auto or one of: {', '.join(sorted(settings.allowed_extensions))}.")
    return value


def effective_format(file: IncomingFile, settings: Settings, override: str | None = None) -> str:
    """Format used to validate and parse the file. With an override the extension is
    not trusted either way; the content check for the override format still applies."""
    validate_filename(file.filename)
    if override is not None:
        return override
    return _extension_of(file, settings)


def _extension_of(file: IncomingFile, settings: Settings) -> str:
    name = file.filename
    if not name or len(name) > MAX_FILENAME_LENGTH or _has_control_characters(name):
        raise UploadRejected(
            422, "INVALID_FILENAME", "Filename is missing, too long or has control characters.",
            name or None,
        )
    # The filename is stored exactly as received but never used in a filesystem path.
    extension = PurePath(name.replace("\\", "/")).suffix.lower().lstrip(".")
    if extension not in settings.allowed_extensions:
        raise UploadRejected(
            415, "UNSUPPORTED_FILE_TYPE",
            f"Allowed file types: {', '.join(sorted(settings.allowed_extensions))}.", name,
        )
    return extension


def _declared_media_type(file: IncomingFile) -> str | None:
    value = (file.content_type or "").strip()
    return value[:MAX_MEDIA_TYPE_LENGTH] or None


def intake_files(
    *,
    session: Session,
    store: LocalEvidenceStore,
    settings: Settings,
    case_id: str,
    files: list[IncomingFile],
    client_address: str | None,
    principal: Principal | None = None,
    operator: str | None = None,
    format_override: str | None = None,
    file_operators: list[str | None] | None = None,
) -> ImportBatch:
    _validate_case_id(case_id)
    operator = validate_operator(operator)
    format_override = validate_format_override(format_override, settings)
    if file_operators is not None and len(file_operators) != len(files):
        raise UploadRejected(422, "INVALID_FILE_OPERATORS",
                             "file_operators must list one entry (or empty) per file, in upload order.")
    # Multi-operator bulk upload: per-file operator, falling back to the import's operator.
    per_file_operators = [validate_operator(o) or operator for o in (file_operators or [None] * len(files))]
    if not files:
        raise UploadRejected(422, "NO_FILES", "At least one file is required.")
    if len(files) > settings.max_files_per_upload:
        raise UploadRejected(
            422, "TOO_MANY_FILES",
            f"At most {settings.max_files_per_upload} files may be uploaded at once.",
        )
    # Cheap checks first; with an override the format is validated against content later.
    extensions = [effective_format(file, settings, format_override) for file in files]

    batch_id = uuid.uuid4()
    now = datetime.now(UTC)
    requested_by = principal.subject if principal else None
    batch = ImportBatch(id=batch_id, case_id=case_id, file_count=len(files), created_at=now,
                        created_by=requested_by, operator=operator,
                        format_override=format_override)
    session.add(batch)

    stored_keys: list[str] = []
    to_mirror: list[tuple[str, str]] = []
    try:
        for file, extension, file_operator in zip(files, extensions, per_file_operators, strict=True):
            source_file, events = _preserve_file(
                store=store, settings=settings, batch=batch, file=file,
                extension=extension, client_address=client_address, principal=principal,
                file_operator=file_operator,
                stored_keys=stored_keys,
            )
            batch.source_files.append(source_file)
            session.add_all(events)
            to_mirror.append((source_file.storage_key, source_file.sha256))
        session.commit()
    except BaseException:
        session.rollback()
        for key in stored_keys:
            try:
                store.discard(key)
            except OSError:
                logger.exception("Could not remove uncommitted evidence file %s", key)
        raise

    for key, sha in to_mirror:  # after the commit: a copy in the shared database, so every instance sees the file
        store.mirror_to_database(key, sha)
    logger.info("Import batch %s: %d file(s) received for case", batch_id, len(files))
    return batch


def _preserve_file(
    *,
    store: LocalEvidenceStore,
    settings: Settings,
    batch: ImportBatch,
    file: IncomingFile,
    extension: str,
    client_address: str | None,
    principal: Principal | None,
    stored_keys: list[str],
    file_operator: str | None = None,
) -> tuple[SourceFile, list[CustodyEvent]]:
    source_file_id = uuid.uuid4()
    storage_key = f"{batch.id}/{source_file_id}.{extension}"
    received_at = datetime.now(UTC)

    try:
        stored = store.store(file.stream, storage_key, settings.max_upload_size_bytes)
    except FileTooLargeError as exc:
        raise UploadRejected(
            413, "FILE_TOO_LARGE",
            f"Each file may be at most {settings.max_upload_size_mb} MB.", file.filename,
        ) from exc
    stored_keys.append(storage_key)
    hashed_at = datetime.now(UTC)

    if stored.size_bytes == 0:
        raise UploadRejected(422, "EMPTY_FILE", "The file is empty.", file.filename)

    detected = detect_media_type(extension, stored.head)
    if detected and extension == "xlsx":
        with store.open_read(storage_key) as handle:
            detected = detected if is_xlsx_package(handle) else None
    if detected is None:
        raise UploadRejected(
            415, "CONTENT_TYPE_MISMATCH",
            f"The file content does not match the {extension.upper()} format.", file.filename,
        )

    # Independent re-read of the preserved copy must reproduce the intake hash.
    verified_sha256 = store.sha256_of(storage_key)
    if verified_sha256 != stored.sha256:
        raise EvidenceStorageError(f"Hash verification failed for {storage_key}")
    stored_at = datetime.now(UTC)

    source_file = SourceFile(
        id=source_file_id,
        import_id=batch.id,
        case_id=batch.case_id,
        original_filename=file.filename,
        file_format=extension,
        declared_media_type=_declared_media_type(file),
        detected_media_type=detected,
        size_bytes=stored.size_bytes,
        sha256=stored.sha256,
        storage_key=storage_key,
        received_at=received_at,
        received_by=principal.subject if principal else None,
        declared_operator=file_operator,
    )

    # Actor is the service itself until authentication exists (#3).
    chain = CustodyChain(
        source_file_id=source_file_id, case_id=batch.case_id, import_id=batch.id,
        # The uploader is the actor when authenticated; otherwise the service itself.
        actor_type=ActorType.USER if principal and principal.authenticated else ActorType.SYSTEM,
        actor_id=principal.subject if principal and principal.authenticated else APPLICATION_NAME,
    )
    chain.append(
        CustodyEventType.RECEIVED,
        occurred_at=received_at,
        details={
            "original_filename": file.filename,
            "file_format": extension,
            "format_source": "override" if batch.format_override else "extension",
            "operator": file_operator,
            "declared_media_type": source_file.declared_media_type,
            "client_address": client_address,
            "requested_by": principal.subject if principal else None,
        },
    )
    chain.append(
        CustodyEventType.HASH_COMPUTED,
        occurred_at=hashed_at,
        sha256_observed=stored.sha256,
        details={"algorithm": "sha256", "size_bytes": stored.size_bytes},
    )
    chain.append(
        CustodyEventType.STORED,
        occurred_at=stored_at,
        sha256_observed=verified_sha256,
        details={
            "storage_backend": store.backend_name,
            "storage_key": storage_key,
            "detected_media_type": detected,
            "verification": "stored copy re-read; SHA-256 matches intake hash",
        },
    )
    return source_file, chain.events
