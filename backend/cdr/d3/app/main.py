"""Application factory.

Run (development):  uvicorn app.main:create_app --factory --env-file .env.development

The interactive API docs pages (Swagger UI / ReDoc) are disabled because FastAPI's default
pages load scripts from an external CDN, which conflicts with the data-residency and
same-origin rules. The OpenAPI JSON document is still served for API documentation.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

from app import __version__
from app.api.errors import register_exception_handlers
from app.api.limits import RequestLimitsMiddleware
from app.api.middleware import RequestContextMiddleware
from app.api.routers import health, locations, records, towers
from app.config import SAMPLE_DATASET, Settings, get_settings
from app.runtime import RuntimeProvider
from app.safeguards import enforce_production_safeguards
from app.schemas.common import ErrorResponse
from app.security.audit import SecurityAuditor
from app.security.dependencies import register_security_handlers
from app.security.log_redaction import install_log_redaction
from app.security.route_guard import assert_routes_classified
from app.security.runtime import SecurityServices


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    enforce_production_safeguards(settings)
    install_log_redaction()  # Step 7: identifier-like digit runs never reach the logs

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        # Step 7: routes added after create_app() are checked again at start-up.
        assert_routes_classified(application, settings)
        yield

    app = FastAPI(
        title="CDR Analysis - Developer 3: Location, Investigation & Reporting",
        version=__version__,
        # Step 7 (decision D-06, PROPOSED): no unauthenticated API description in production.
        openapi_url=None if settings.is_production else f"{settings.api_prefix}/d3/openapi.json",
        docs_url=None,
        redoc_url=None,
        debug=False,
        lifespan=lifespan,
        responses={
            400: {"model": ErrorResponse},
            500: {"model": ErrorResponse},
        },
    )
    app.state.settings = settings
    # Step 7: fail-closed security ports; security events go through the outbox when a
    # database is configured (production refuses protected requests without it).
    app.state.security = SecurityServices(settings, auditor=SecurityAuditor.from_settings(settings))

    register_exception_handlers(app)
    register_security_handlers(app)
    # Step 7: request limits (inner), request context (outer, adds X-Request-ID to all).
    app.add_middleware(
        RequestLimitsMiddleware,
        max_json_body_bytes=settings.max_json_body_bytes,
        max_json_depth=settings.max_json_depth,
    )
    app.add_middleware(
        RequestContextMiddleware,
        header_name=settings.request_id_header,
        data_mode=None if settings.is_production else SAMPLE_DATASET,
    )
    # Phase 1 feature services (database, file store, intake, data ports) - built lazily,
    # fail closed (503) when not configured.
    app.state.runtime = RuntimeProvider(settings)
    app.include_router(health.router, prefix=settings.api_prefix)
    app.include_router(towers.router, prefix=settings.api_prefix)  # D3-01
    app.include_router(locations.router, prefix=settings.api_prefix)  # D3-02 .. D3-09
    app.include_router(records.router, prefix=settings.api_prefix)  # D3-10 .. D3-13
    assert_routes_classified(app, settings)  # Step 7: deny-by-default route guard
    return app
