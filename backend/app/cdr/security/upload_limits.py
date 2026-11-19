"""Reject unauthenticated or oversized upload requests before the body is read.

FastAPI parses multipart forms (spooling file parts to temporary files) before any
route code or dependency runs, and Starlette does not cap file-part size. This ASGI
middleware therefore checks, from headers only:
1. authentication (if an authenticator is given), so anonymous clients cannot make
   the server spool large bodies;
2. the declared Content-Length against the request limit.
Each file's size is checked again while it is copied into evidence storage, and the
route re-checks authentication and case access.
"""

import logging
from collections.abc import Callable

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

logger = logging.getLogger(__name__)


class UploadSizeLimitMiddleware:
    def __init__(self, app: ASGIApp, *, path: str, limit_provider: Callable[[], int],
                 authenticator: Callable[[Scope], None] | None = None) -> None:
        """`authenticator(scope)` must raise an exception with `status_code`, `code` and `message`
        attributes to reject the request. It gets the whole ASGI scope (headers, state), not only the
        Authorization header: the CDR session is a cookie."""
        self.app = app
        self.path = path.rstrip("/")
        self.limit_provider = limit_provider
        self.authenticator = authenticator

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if (
            scope["type"] != "http"
            or scope["method"] != "POST"
            or _route_path(scope).rstrip("/") != self.path
        ):
            await self.app(scope, receive, send)
            return

        headers = dict(scope["headers"])

        if self.authenticator is not None:
            try:
                self.authenticator(scope)
            except Exception as exc:  # AuthError or settings failure
                status = getattr(exc, "status_code", 503)
                code = getattr(exc, "code", "UPLOADS_UNAVAILABLE")
                message = getattr(exc, "message", "Uploads are temporarily unavailable.")
                if status == 503 and not hasattr(exc, "status_code"):
                    logger.exception("Upload authentication unavailable")
                extra = {"WWW-Authenticate": "Bearer"} if status == 401 else None
                await _reject(scope, receive, send, status, code, message, extra)
                return

        raw_length = headers.get(b"content-length")
        if raw_length is None:
            await _reject(scope, receive, send, 411, "LENGTH_REQUIRED",
                          "Uploads must declare a Content-Length.")
            return
        try:
            length = int(raw_length)
        except ValueError:
            await _reject(scope, receive, send, 400, "INVALID_CONTENT_LENGTH",
                          "Content-Length is not a number.")
            return

        try:
            limit = self.limit_provider()
        except Exception:  # e.g. settings incomplete
            logger.exception("Upload limits unavailable")
            await _reject(scope, receive, send, 503, "UPLOADS_UNAVAILABLE",
                          "Uploads are temporarily unavailable.")
            return

        if length > limit:
            await _reject(scope, receive, send, 413, "REQUEST_TOO_LARGE",
                          f"The upload request exceeds the maximum of {limit} bytes.")
            return
        await self.app(scope, receive, send)


def _route_path(scope: Scope) -> str:
    """The path below the place the application is mounted (a mounted application may see the full path or the one below its
    mount, depending on the Starlette version)."""
    path = scope["path"]
    root = scope.get("root_path", "")
    return path[len(root):] if root and path.startswith(root) else path


async def _reject(scope: Scope, receive: Receive, send: Send, status: int, code: str,
                  message: str, headers: dict[str, str] | None = None) -> None:
    response = JSONResponse({"detail": {"code": code, "message": message}},
                            status_code=status, headers=headers)
    await response(scope, receive, send)
