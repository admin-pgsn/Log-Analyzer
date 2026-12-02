"""Protected release of stored evidence and reports (Step 7, Stages 7.4 and 7.5).

``verified_release`` (reads) and ``export_policy.authorized_export`` (exports) are the ONLY
ways a D3 route may stream a stored file; both use ``_release``:

1. re-read the stored record and require that the request's SecurityContext holds an ALLOW
   decision for the operation on the object's **stored** case (so a route cannot release a
   file using a decision made for another case);
2. verify the whole file (existing Step 4 verified streaming; actor = authenticated subject);
3. write the custody event (``evidence.accessed`` / ``report.exported``) in its own committed
   transaction BEFORE the first byte - if that fails, nothing is released (503);
4. stream the verified bytes with ``Repr-Digest``, ``Cache-Control: no-store``,
   ``Content-Disposition: attachment`` and ``X-Content-Type-Options: nosniff``.

Denied requests never open, decrypt or hash the file.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from fastapi.responses import StreamingResponse

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.outbox.writer import EventType, append_event
from app.cdr.security.context import SecurityContext
from app.cdr.security.dependencies import EXPORT_OPERATIONS, forbidden, unavailable
from app.cdr.security.operations import ProtectedOperation
from app.cdr.security.resources import stored_file
from app.cdr.storage.errors import FileIntegrityError, FileMissing, InvalidFileState
from app.cdr.storage.file_store import FileStore, VerifiedDownload
from app.cdr.storage.streaming import repr_digest, safe_download_name

logger = logging.getLogger("d3.security")

RELEASE_EVENTS: dict[ProtectedOperation, EventType] = {
    ProtectedOperation.EVIDENCE_READ: EventType.EVIDENCE_ACCESSED,
    ProtectedOperation.REPORT_READ: EventType.EVIDENCE_ACCESSED,
    ProtectedOperation.TOWER_READ: EventType.EVIDENCE_ACCESSED,
    ProtectedOperation.REPORT_EXPORT: EventType.REPORT_EXPORTED,
}


def _decision_id(ctx: SecurityContext, operation: ProtectedOperation, case_id: str | None):
    for d in reversed(ctx.decisions):
        if d.kind == "authorization" and d.allowed and d.subject == operation.value:
            if d.case_id == case_id:
                return d.decision_id
    return None


def verified_release(
    ctx: SecurityContext,
    store: FileStore,
    file_id: uuid.UUID,
    operation: ProtectedOperation,
    *,
    download_name: str | None = None,
    details: dict[str, Any] | None = None,
) -> StreamingResponse:
    """Release a stored file for a read operation.

    Exports are refused here: they must go through
    ``app.cdr.security.export_policy.authorized_export`` (justification, format, export tag).
    """
    if operation in EXPORT_OPERATIONS:
        raise forbidden()
    return _release(ctx, store, file_id, operation, download_name=download_name, details=details)


def _release(
    ctx: SecurityContext,
    store: FileStore,
    file_id: uuid.UUID,
    operation: ProtectedOperation,
    *,
    download_name: str | None = None,
    details: dict[str, Any] | None = None,
) -> StreamingResponse:
    if operation not in RELEASE_EVENTS:
        raise forbidden()
    info = stored_file(store, file_id)
    if not ctx.allowed(operation, info.case_id):
        # No decision for this object's stored case: refuse before touching the file.
        raise forbidden()
    actor = ctx.principal.subject_id
    try:
        download = store.open_verified(file_id, actor=actor)
    except InvalidFileState:
        raise ApiError(409, ErrorCode.CONFLICT, "The file is not available for download.") from None
    except (FileIntegrityError, FileMissing):
        raise ApiError(
            500, ErrorCode.INTEGRITY_FAILURE, "The stored file failed its integrity check."
        ) from None
    try:
        with store.sessions.begin() as session:
            append_event(
                session,
                event_type=RELEASE_EVENTS[operation],
                aggregate_key=f"file:{file_id}",
                actor=actor,
                target_type="file",
                target_id=str(file_id),
                case_id=info.case_id,
                details={
                    "operation": operation.value,
                    "decision_id": _decision_id(ctx, operation, info.case_id),
                    "request_id": ctx.request_id,
                    "principal_kind": ctx.principal.kind.value,
                    "content_sha256": info.content_sha256,
                    "size_bytes": info.size_bytes,
                }
                | (details or {}),
            )
    except Exception as exc:  # noqa: BLE001 - no custody record means no release
        download.close()
        logger.error("custody event not recorded, release refused (%s)", type(exc).__name__)
        raise unavailable() from None
    return _response(download, file_id, download_name)


def _response(
    download: VerifiedDownload, file_id: uuid.UUID, download_name: str | None
) -> StreamingResponse:
    info = download.info
    filename = safe_download_name(download_name, file_id)
    headers = {
        "Content-Length": str(info.size_bytes),
        "Repr-Digest": repr_digest(info.content_sha256 or ""),
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(
        download.iter_chunks(), media_type="application/octet-stream", headers=headers
    )


def authorized_quarantine_release(
    ctx: SecurityContext, intake: Any, store: FileStore, file_id: uuid.UUID, *, note: str
):
    """Release a quarantined upload. The reviewer is ALWAYS the authenticated subject.

    Requires an ALLOW decision for ``cdr.d3.upload.review`` (tower uploads carry no case).
    The Step 5 separation of duties (reviewer != uploader) still applies in the service and
    the database.
    """
    info = stored_file(store, file_id)
    if info.case_id is not None or not ctx.allowed(ProtectedOperation.UPLOAD_REVIEW, None):
        raise forbidden()
    return intake.release(file_id, reviewer=ctx.principal.subject_id, note=note)
