"""Standard error envelope and exception handlers.

Rules:
* every error response uses ``{"error": {code, message, details, request_id}}``;
* validation errors never echo submitted values (they may contain identifiers);
* unexpected errors never expose internal details to the client.
"""

from __future__ import annotations

import logging
from enum import StrEnum

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.cdr.api.request_context import current_request_id
from app.cdr.schemas.common import ErrorBody, ErrorDetail, ErrorResponse

logger = logging.getLogger("d3.api")


class ErrorCode(StrEnum):
    VALIDATION_ERROR = "VALIDATION_ERROR"
    UNAUTHENTICATED = "UNAUTHENTICATED"
    FORBIDDEN = "FORBIDDEN"
    CASE_ACCESS_DENIED = "CASE_ACCESS_DENIED"
    NOT_FOUND = "NOT_FOUND"
    METHOD_NOT_ALLOWED = "METHOD_NOT_ALLOWED"
    CONFLICT = "CONFLICT"
    DUPLICATE_FILE = "DUPLICATE_FILE"
    SUMMARY_FINALIZED = "SUMMARY_FINALIZED"
    REPORT_NOT_READY = "REPORT_NOT_READY"
    VERIFICATION_IN_PROGRESS = "VERIFICATION_IN_PROGRESS"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    UNSUPPORTED_MEDIA_TYPE = "UNSUPPORTED_MEDIA_TYPE"
    LIMIT_EXCEEDED = "LIMIT_EXCEEDED"
    UNPROCESSABLE = "UNPROCESSABLE"
    UPSTREAM_UNAVAILABLE = "UPSTREAM_UNAVAILABLE"
    INTEGRITY_FAILURE = "INTEGRITY_FAILURE"
    UPLOAD_REJECTED = "UPLOAD_REJECTED"
    RELEASE_DENIED = "RELEASE_DENIED"
    INTERNAL_ERROR = "INTERNAL_ERROR"


_HTTP_STATUS_TO_CODE: dict[int, ErrorCode] = {
    400: ErrorCode.VALIDATION_ERROR,
    401: ErrorCode.UNAUTHENTICATED,
    403: ErrorCode.FORBIDDEN,
    404: ErrorCode.NOT_FOUND,
    405: ErrorCode.METHOD_NOT_ALLOWED,
    409: ErrorCode.CONFLICT,
    413: ErrorCode.PAYLOAD_TOO_LARGE,
    415: ErrorCode.UNSUPPORTED_MEDIA_TYPE,
    422: ErrorCode.UNPROCESSABLE,
    502: ErrorCode.UPSTREAM_UNAVAILABLE,
    503: ErrorCode.UPSTREAM_UNAVAILABLE,
}

_DEFAULT_MESSAGES: dict[ErrorCode, str] = {
    ErrorCode.VALIDATION_ERROR: "The request is invalid.",
    ErrorCode.UNAUTHENTICATED: "Authentication is required.",
    ErrorCode.FORBIDDEN: "You do not have permission to perform this action.",
    ErrorCode.NOT_FOUND: "The requested resource was not found.",
    ErrorCode.METHOD_NOT_ALLOWED: "This method is not allowed for this resource.",
    ErrorCode.INTERNAL_ERROR: "An unexpected error occurred.",
    ErrorCode.UPSTREAM_UNAVAILABLE: "A dependent service is unavailable.",
}


class ApiError(Exception):
    """Raise from services/routers to return a standard error envelope."""

    def __init__(
        self,
        status_code: int,
        code: ErrorCode,
        message: str,
        details: list[ErrorDetail] | None = None,
    ):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message
        self.details = details or []


def error_payload(code: ErrorCode, message: str, details: list[ErrorDetail] | None = None) -> dict:
    return ErrorResponse(
        error=ErrorBody(
            code=code.value,
            message=message,
            details=details or [],
            request_id=current_request_id(),
        )
    ).model_dump()


def _validation_details(exc: RequestValidationError) -> list[ErrorDetail]:
    details: list[ErrorDetail] = []
    for err in exc.errors():
        loc = [str(part) for part in err.get("loc", ())]
        # Drop the location kind ("query", "body", "path", "header").
        field = ".".join(loc[1:]) if len(loc) > 1 else (loc[0] if loc else None)
        # Only the message is returned; the submitted value ("input") is never echoed.
        details.append(ErrorDetail(field=field, issue=str(err.get("msg", "invalid value"))))
    return details


async def _api_error_handler(_: Request, exc: ApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.code, exc.message, exc.details),
    )


async def _validation_handler(_: Request, exc: RequestValidationError) -> JSONResponse:
    return JSONResponse(
        status_code=400,
        content=error_payload(
            ErrorCode.VALIDATION_ERROR,
            _DEFAULT_MESSAGES[ErrorCode.VALIDATION_ERROR],
            _validation_details(exc),
        ),
    )


async def _http_exception_handler(_: Request, exc: StarletteHTTPException) -> JSONResponse:
    code = _HTTP_STATUS_TO_CODE.get(
        exc.status_code,
        ErrorCode.INTERNAL_ERROR if exc.status_code >= 500 else ErrorCode.VALIDATION_ERROR,
    )
    message = _DEFAULT_MESSAGES.get(code, "The request could not be completed.")
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(code, message),
        headers=getattr(exc, "headers", None),
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _api_error_handler)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _validation_handler)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _http_exception_handler)  # type: ignore[arg-type]


def internal_error_payload() -> dict:
    return error_payload(ErrorCode.INTERNAL_ERROR, _DEFAULT_MESSAGES[ErrorCode.INTERNAL_ERROR])
