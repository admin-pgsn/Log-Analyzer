"""The CDR Analysis applications, inside the main backend.

Each part is a FastAPI application of its own, mounted by app/main.py (Starlette mounts do not run a mounted application's own
start-up, so `prepare()` and `shutdown()` are called from the main application's lifespan instead). They are separate
applications, not routers of one, because each has its own error handling (the import part answers `{"detail": {"code": ...}}`,
the analytics part a plain string) that the screens depend on:

* `create_import_app()`    call-record import, evidence, cases          at /api/cdr/proxy/d1
* `create_analytics_app()` search, analytics, labels, reports, audit    at /api/cdr/proxy/d2
* `create_location_app()`  towers, locations, records, reports        at /api/cdr (cases/<case>/..., d3/..., towers/..., evidence/...)

Every request first passes `CdrSessionMiddleware` (app/cdr/api/session_guard.py): a valid CDR session, the open case only, and
read-only for viewers. Only then does the part's own code run.
"""

import logging
import uuid

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import DBAPIError, OperationalError
from starlette.types import ASGIApp, Receive, Scope, Send
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.cdr.api.routes import (
    anomalies, audit, behaviour, cases, contacts, devices, evidence, frequency, graph, health, imports, labels, links, merge, meta,
    location_health, locations, records, report, search, towers,
)
from app.cdr.api.errors import register_exception_handlers
from app.cdr.api.limits import RequestLimitsMiddleware
from app.cdr.api.middleware import RequestContextMiddleware
from app.cdr.api.session_guard import CdrSessionMiddleware
from app.cdr.core import analytics_config, location_host
from app.cdr.core.location_config import SAMPLE_DATASET, __version__ as location_version
from app.cdr.core.location_runtime import RuntimeProvider
from app.cdr.core.location_safeguards import enforce_production_safeguards
from app.cdr.core.config import MULTIPART_OVERHEAD_BYTES, Settings, get_settings
from app.cdr.db import pooling
from app.cdr.integrations.geo import GeoUnavailableError
from app.cdr.schemas.common import ErrorResponse
from app.cdr.security.audit import SecurityAuditor
from app.cdr.security.dependencies import register_security_handlers
from app.cdr.security.log_redaction import install_log_redaction
from app.cdr.security.route_guard import assert_routes_classified
from app.cdr.security.runtime import SecurityServices
from app.cdr.security.auth import authenticate_scope
from app.cdr.security.upload_limits import UploadSizeLimitMiddleware
from app.cdr.services.evidence_service import EvidenceStorageError
from app.cdr.services.search_service import NotFoundError
from app.core.config import get_settings as get_application_settings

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
    """Called once when the main application starts: the import part's folders, and the analytics part's configuration (an
    invalid configuration is logged, not fatal: the main application keeps running and that part answers 503)."""
    current = _try_settings()
    if current and current.upload_temp_dir:
        current.upload_temp_dir.mkdir(parents=True, exist_ok=True)
    if current and current.auth_mode == "disabled":
        logger.warning("CDR import: AUTH_MODE=disabled: all endpoints are open (development only).")
    try:
        analytics_config.get_settings()
    except Exception:
        logger.exception("CDR search & analytics is not configured correctly; it will answer 503")


def shutdown() -> None:
    """Called when the main application stops: closes the analytics part's database pools."""
    pooling.close_all()


def create_import_app() -> FastAPI:
    settings = _try_settings()

    app = FastAPI(title="CDR Analysis - Import")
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


# ---------------------------------------------------------------------------------------------- search & analytics
ANALYTICS_ROUTERS = (search, graph, links, frequency, contacts, behaviour, devices, anomalies, audit, labels, merge, report)


def create_analytics_app() -> FastAPI:
    """CDR search & communication analysis. Its routes are the service's own (/search, /analytics/..., /labels, /audit-events,
    /cases, ...); the main application mounts it at /api/cdr/proxy/d2."""
    app = FastAPI(
        title="CDR Search and Communication Analysis API",
        description=(
            "Search and Communication Analysis.\n\n"
            "All data endpoints are scoped by the required `case_id` query parameter. "
            "Associations and indicators are observations from CDR records, not proof of identity "
            "or wrongdoing. Every analytical result carries the supporting record ids."
        ),
        version="2.0.0",
    )

    @app.middleware("http")
    async def auth_mode_header(request: Request, call_next):
        response = await call_next(request)
        try:
            response.headers["X-Auth-Mode"] = analytics_config.get_settings().auth_mode
        except Exception:  # configuration invalid: the request already failed with its own error
            pass
        return response

    app.add_middleware(CdrSessionMiddleware)  # outermost: the session checks run before anything else

    # The service's own CSV import is not reachable: files are imported with the import screens (the forwarding proxy refused it
    # the same way).
    @app.api_route("/import", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    @app.api_route("/import/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    async def _no_import(rest: str = ""):
        raise HTTPException(status_code=403, detail="Import files with the Import & Evidence screens")

    # ------------------------------------------------------------ error handling
    @app.exception_handler(ValueError)
    async def value_error_handler(request: Request, exc: ValueError):
        return JSONResponse(status_code=422, content={"detail": str(exc)})

    @app.exception_handler(NotFoundError)
    async def not_found_handler(request: Request, exc: NotFoundError):
        return JSONResponse(status_code=404, content={"detail": str(exc)})

    @app.exception_handler(GeoUnavailableError)
    async def geo_unavailable_handler(request: Request, exc: GeoUnavailableError):
        return JSONResponse(status_code=503, content={"detail": str(exc), "integration": "geo"})

    @app.exception_handler(analytics_config.ConfigurationError)
    async def not_configured_handler(request: Request, exc: analytics_config.ConfigurationError):
        logger.error("CDR search & analytics is not configured: %s", exc)
        return JSONResponse(status_code=503, content={"detail": "CDR search & analytics is not configured correctly."})

    @app.exception_handler(psycopg.Error)
    async def db_error_handler(request: Request, exc: psycopg.Error):
        logger.exception("Database error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "A database error occurred. See server logs."})

    @app.exception_handler(Exception)
    async def unhandled_error_handler(request: Request, exc: Exception):
        logger.exception("Unhandled error on %s", request.url.path)
        return JSONResponse(status_code=500, content={"detail": "Internal server error."})

    for module in ANALYTICS_ROUTERS:
        app.include_router(module.router)
    return app


# ---------------------------------------------------------------------------------------------- location & reports
def create_location_app() -> FastAPI:
    """Cell towers, location analysis, findings and court reports. The routes are the part's own (`cases/<case>/...`, `d3/...`,
    `towers/...`, `evidence/...`), at the root of this application; the main application mounts it at /api/cdr.

    Its runtime and security services are built on the first request (core/location_host.py), not here."""
    settings = location_host.build_settings(get_application_settings())
    enforce_production_safeguards(settings)
    # Identifier-like digit runs never reach the logs: for the CDR loggers (the part used to be a process of its own, where this
    # was every logger; here it must not change the logs of the rest of the application).
    install_log_redaction(scope=("app.cdr", "cdr", "d3"))

    app = FastAPI(
        title="CDR Analysis - Location, Investigation & Reporting",
        version=location_version,
        # no unauthenticated API description in production (decision D-06, PROPOSED)
        openapi_url=None if settings.is_production else f"{settings.api_prefix}/d3/openapi.json",
        docs_url=None,
        redoc_url=None,
        debug=False,
        responses={400: {"model": ErrorResponse}, 500: {"model": ErrorResponse}},
    )
    app.state.settings = settings
    # fail-closed security ports until the host gives the real ones (location_host.ensure_ready)
    app.state.security = SecurityServices(settings, auditor=SecurityAuditor.from_settings(settings))
    register_exception_handlers(app)
    register_security_handlers(app)
    app.add_middleware(RequestLimitsMiddleware, max_json_body_bytes=settings.max_json_body_bytes,
                       max_json_depth=settings.max_json_depth)
    app.add_middleware(RequestContextMiddleware, header_name=settings.request_id_header,
                       data_mode=None if settings.is_production else SAMPLE_DATASET)
    # outermost: the session checks and the part's credential, before anything else (no read-only rule here: the part's token
    # carries the role, and some of its POSTs only read)
    app.add_middleware(CdrSessionMiddleware, read_only=False, on_session=location_host.gate)
    app.state.runtime = RuntimeProvider(settings)
    for module in (location_health, towers, locations, records):
        app.include_router(module.router, prefix=settings.api_prefix)
    assert_routes_classified(app, settings)  # deny-by-default route guard
    return app
