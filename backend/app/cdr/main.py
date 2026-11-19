"""The CDR Analysis application, inside the main backend.

`create_cdr_app()` builds one FastAPI application with the CDR routers, mounted by app/main.py (Starlette mounts do not run a
mounted application's own start-up, so `prepare()` is called from the main application's lifespan instead).

Today it holds the import service (call-record import, evidence, cases). Search and analytics, and location and reports,
follow into the same application.

Every request first passes `CdrSessionMiddleware` (app/cdr/api/session_guard.py): a valid CDR session, the open case only, and
read-only for viewers. Only then does the service's own code run.
"""

import logging
import uuid

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.cdr.api.routes import cases, evidence, health, imports, meta
from app.cdr.api.session_guard import CdrSessionMiddleware
from app.cdr.core.config import MULTIPART_OVERHEAD_BYTES, Settings, get_settings
from app.cdr.security.auth import authenticate_scope
from app.cdr.security.upload_limits import UploadSizeLimitMiddleware
from app.cdr.services.evidence_service import EvidenceStorageError

logger = logging.getLogger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"


class RequestIdMiddleware:
    """Propagates a client X-Request-ID (if sane) or generates one; echoed in responses
    and error bodies for log correlation."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        incoming = dict(scope["headers"]).get(b"x-request-id", b"").decode("latin-1")
        request_id = incoming if 0 < len(incoming) <= 128 and incoming.isprintable() else uuid.uuid4().hex
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_id(message):
            if message["type"] == "http.response.start":
                message.setdefault("headers", []).append(
                    (REQUEST_ID_HEADER.lower().encode(), request_id.encode("latin-1")))
            await send(message)

        await self.app(scope, receive, send_with_id)


def _request_id(request: Request) -> str | None:
    return getattr(request.state, "request_id", None)


def _try_settings() -> Settings | None:
    try:
        return get_settings()
    except Exception:  # settings incomplete; /health still works
        return None


def prepare() -> None:
    """Called once when the main application starts: makes sure the import service's folders exist."""
    current = _try_settings()
    if current and current.upload_temp_dir:
        current.upload_temp_dir.mkdir(parents=True, exist_ok=True)
    if current and current.auth_mode == "disabled":
        logger.warning("CDR import: AUTH_MODE=disabled: all endpoints are open (development only).")


def create_cdr_app() -> FastAPI:
    settings = _try_settings()

    app = FastAPI(title="CDR Analysis")
    prefix = settings.api_prefix if settings else ""

    # Middleware added last runs first: the session guard, then the request id, ..., the upload limits closest to the routes.
    app.add_middleware(
        UploadSizeLimitMiddleware,
        path=prefix + imports.UPLOAD_PATH,
        limit_provider=lambda: get_settings().max_upload_request_bytes,
        authenticator=lambda scope: authenticate_scope(scope, get_settings()),
    )
    app.add_middleware(  # single candidate file for preview
        UploadSizeLimitMiddleware,
        path=prefix + imports.PREVIEW_PATH,
        limit_provider=lambda: get_settings().max_upload_size_bytes + MULTIPART_OVERHEAD_BYTES,
        authenticator=lambda scope: authenticate_scope(scope, get_settings()),
    )
    if settings and settings.cors_origins:
        app.add_middleware(
            CORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=False,
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["Authorization", "Content-Type", REQUEST_ID_HEADER],
            expose_headers=[REQUEST_ID_HEADER],
        )
    if settings and settings.trusted_proxy_hosts:
        app.add_middleware(ProxyHeadersMiddleware, trusted_hosts=settings.trusted_proxy_hosts)
    app.add_middleware(RequestIdMiddleware)
    app.add_middleware(CdrSessionMiddleware)

    app.include_router(health.router)
    for router in (meta.router, imports.router, evidence.router, cases.router):
        app.include_router(router, prefix=prefix)

    @app.exception_handler(EvidenceStorageError)
    async def _storage_error(request: Request, exc: EvidenceStorageError) -> JSONResponse:
        logger.error("Evidence storage failure: %s", exc)
        return JSONResponse(status_code=500, content={"detail": {
            "code": "EVIDENCE_STORAGE_ERROR",
            "message": "The file could not be preserved. Nothing was kept.",
            "request_id": _request_id(request)}})

    @app.exception_handler(OperationalError)
    async def _database_unavailable(request: Request, exc: DBAPIError) -> JSONResponse:
        logger.error("Database unavailable: %s", exc.__class__.__name__)
        return JSONResponse(status_code=503, content={"detail": {
            "code": "DATABASE_UNAVAILABLE", "message": "The database is temporarily unavailable.",
            "request_id": _request_id(request)}})

    @app.exception_handler(Exception)
    async def _unexpected(request: Request, exc: Exception) -> JSONResponse:
        logger.exception("Unhandled error (request %s)", _request_id(request))
        return JSONResponse(status_code=500, content={"detail": {
            "code": "INTERNAL_ERROR", "message": "An unexpected error occurred.",
            "request_id": _request_id(request)}})

    return app
