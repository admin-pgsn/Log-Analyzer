"""Response envelope and error mapping shared by the D3 feature routers (Phase 1).

Success: ``{data, page?: {limit, next_cursor}, meta: {case_id, generated_at, ...}}`` (plan
section 6.1, DR-21 PROPOSED). Service errors map to the standard error envelope with fixed
messages; nothing from the request or the data is echoed.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any, TypeVar

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.schemas.common import ErrorDetail

T = TypeVar("T")

APPROXIMATE = "approximate_tower_based"
LOCATION_NOTICE = (
    "Locations are serving-tower sites, not device positions. Tower-based location is approximate."
)


def ok(
    data: Any,
    *,
    case_id: str | None = None,
    limit: int | None = None,
    next_cursor: str | None = None,
    location: bool = False,
    notice: str | None = None,
    disclaimer: str | None = None,
    extra_meta: dict | None = None,
) -> dict:
    meta: dict[str, Any] = {"case_id": case_id, "generated_at": datetime.now(UTC).isoformat()}
    if location:
        meta["location_precision"] = APPROXIMATE
        meta["notice"] = notice or LOCATION_NOTICE
    elif notice:
        meta["notice"] = notice
    if disclaimer:
        meta["disclaimer"] = disclaimer
    if extra_meta:
        meta.update(extra_meta)
    body: dict[str, Any] = {"data": data, "meta": meta}
    if limit is not None:
        body["page"] = {"limit": limit, "next_cursor": next_cursor}
    return body


def invalid(code: str) -> ApiError:
    """400 with a fixed issue code (never the submitted value)."""
    return ApiError(
        400, ErrorCode.VALIDATION_ERROR, "The request is invalid.", [ErrorDetail(issue=code)]
    )


_NOT_FOUND = frozenset(
    {
        "batch_not_found",
        "tower_not_found",
        "report_not_found",
        "evidence_not_found",
        "finding_not_found",
        "summary_final_not_found",
        "verification_not_found",
    }
)
_CONFLICT = frozenset(
    {
        "batch_not_awaiting_release",
        "file_not_released",
        "validate_only_batch",
        "finalize_conflict",
        "verification_unchanged",
        "unsupported_format",
        "finding_already_reviewed",
        "verification_in_progress",
    }
)


def map_service_errors[T](call: Callable[[], T]) -> T:
    """Run ``call`` and translate D3 service exceptions into API errors."""
    from app.cdr.intake.errors import UploadRejected
    from app.cdr.integrations.sources import (
        CallerContextError,
        InvalidCursor,
        SourceContractViolation,
        SourceError,
        SourceNotFound,
    )
    from app.cdr.services.errors import ServiceDenied, ServiceRefused
    from app.cdr.storage.errors import ReleaseDenied

    try:
        return call()
    except ServiceDenied:
        raise ApiError(
            403, ErrorCode.FORBIDDEN, "You do not have permission to perform this action."
        ) from None
    except CallerContextError:
        raise ApiError(
            403, ErrorCode.FORBIDDEN, "You do not have permission to perform this action."
        ) from None
    except ServiceRefused as exc:
        code = exc.code
        if code in _NOT_FOUND:
            raise ApiError(
                404, ErrorCode.NOT_FOUND, "The requested resource was not found."
            ) from None
        if code == "file_too_large":
            raise ApiError(413, ErrorCode.PAYLOAD_TOO_LARGE, "The file is too large.") from None
        if code in _CONFLICT:
            raise ApiError(
                409,
                ErrorCode.CONFLICT,
                "The request conflicts with the current state.",
                [ErrorDetail(issue=code)],
            ) from None
        if code.startswith("limit_"):
            raise ApiError(
                422,
                ErrorCode.LIMIT_EXCEEDED,
                "The request exceeds a processing limit.",
                [ErrorDetail(issue=code)],
            ) from None
        raise ApiError(
            400, ErrorCode.VALIDATION_ERROR, "The request is invalid.", [ErrorDetail(issue=code)]
        ) from None
    except ReleaseDenied:
        raise ApiError(409, ErrorCode.RELEASE_DENIED, "The file cannot be released.") from None
    except UploadRejected as exc:
        raise ApiError(
            422,
            ErrorCode.UPLOAD_REJECTED,
            "The upload was rejected.",
            [ErrorDetail(issue=exc.code.value)],
        ) from None
    except InvalidCursor:
        raise ApiError(400, ErrorCode.VALIDATION_ERROR, "The paging cursor is invalid.") from None
    except SourceNotFound:
        raise ApiError(404, ErrorCode.NOT_FOUND, "The requested resource was not found.") from None
    except SourceContractViolation:
        raise ApiError(
            503,
            ErrorCode.UPSTREAM_UNAVAILABLE,
            "A data source returned invalid data.",
        ) from None
    except SourceError:
        raise ApiError(
            503, ErrorCode.UPSTREAM_UNAVAILABLE, "A required data source is unavailable."
        ) from None
