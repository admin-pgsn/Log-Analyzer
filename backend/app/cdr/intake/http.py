"""Mapping of intake errors to the standard API error envelope (for future endpoints).

Upload and review endpoints are added with D3-01 (Phase 1) behind the Step 7 security
framework; this module fixes the HTTP behaviour now so it is tested and documented.
"""

from __future__ import annotations

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.intake.errors import RejectionCode, UploadRejected
from app.cdr.storage.errors import FileTooLarge, ReleaseDenied

_UNSUPPORTED = frozenset(
    {
        RejectionCode.EXTENSION_NOT_ALLOWED,
        RejectionCode.DECLARED_MEDIA_TYPE_NOT_ALLOWED,
        RejectionCode.FILENAME_DOUBLE_EXTENSION,
    }
)


def upload_rejected_to_api_error(exc: UploadRejected) -> ApiError:
    if exc.code is RejectionCode.DECLARED_SIZE_TOO_LARGE:
        return ApiError(413, ErrorCode.PAYLOAD_TOO_LARGE, exc.message)
    if exc.code in _UNSUPPORTED:
        return ApiError(415, ErrorCode.UNSUPPORTED_MEDIA_TYPE, exc.message)
    return ApiError(400, ErrorCode.UPLOAD_REJECTED, exc.message)


def file_too_large_to_api_error(_: FileTooLarge) -> ApiError:
    return ApiError(413, ErrorCode.PAYLOAD_TOO_LARGE, "The file exceeds the maximum size.")


def release_denied_to_api_error(exc: ReleaseDenied) -> ApiError:
    return ApiError(409, ErrorCode.RELEASE_DENIED, str(exc))
