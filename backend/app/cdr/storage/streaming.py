"""HTTP helper for verified file downloads (used by future endpoints, e.g. D3-10 reports).

No public download endpoint exists in Phase 0: endpoints that release evidence need the
authentication, RBAC and case-scope checks built in Step 7.
"""

from __future__ import annotations

import base64
import re
import uuid

from fastapi.responses import StreamingResponse

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.storage.errors import (
    FileIntegrityError,
    FileMissing,
    FileNotFoundInStore,
    InvalidFileState,
)
from app.cdr.storage.file_store import FileStore

_SAFE_NAME = re.compile(r"[^A-Za-z0-9._-]")


def repr_digest(content_sha256_hex: str) -> str:
    """RFC 9530 ``Repr-Digest`` value, e.g. ``sha-256=:<base64>:``."""
    return f"sha-256=:{base64.b64encode(bytes.fromhex(content_sha256_hex)).decode()}:"


def safe_download_name(name: str | None, file_id: uuid.UUID) -> str:
    cleaned = _SAFE_NAME.sub("_", name or "").strip("._")[:120]
    return cleaned or f"{file_id}.bin"


def verified_file_response(
    store: FileStore, file_id: uuid.UUID, *, actor: str, download_name: str | None = None
) -> StreamingResponse:
    """Verify the whole file first, then stream it from the same handle.

    Integrity problems found before streaming return 500 INTEGRITY_FAILURE. A problem found
    during streaming aborts the response before its final chunk (the client receives an
    incomplete body and must not trust it; the Repr-Digest header lets clients check).
    """
    try:
        download = store.open_verified(file_id, actor=actor)
    except FileNotFoundInStore:
        raise ApiError(404, ErrorCode.NOT_FOUND, "The requested file was not found.") from None
    except InvalidFileState:
        raise ApiError(409, ErrorCode.CONFLICT, "The file is not available for download.") from None
    except (FileIntegrityError, FileMissing):
        raise ApiError(
            500, ErrorCode.INTEGRITY_FAILURE, "The stored file failed its integrity check."
        ) from None
    info = download.info
    filename = safe_download_name(download_name, file_id)
    headers = {
        "Content-Length": str(info.size_bytes),
        "Repr-Digest": repr_digest(info.content_sha256),
        "Content-Disposition": f'attachment; filename="{filename}"',
        "Cache-Control": "no-store",
        "X-Content-Type-Options": "nosniff",
    }
    return StreamingResponse(
        download.iter_chunks(), media_type="application/octet-stream", headers=headers
    )
