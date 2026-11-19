"""IPDR FastAPI sub-application factory.

Mounted at /ipdr-ui by the main backend's create_app().
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.staticfiles import StaticFiles

from app.ipdr import __version__
from app.ipdr.api.health import router as health_router
from app.ipdr.api.anomaly_routes import router as anomaly_router
from app.ipdr.api.export_routes import router as export_router
from app.ipdr.api.ingest_routes import router as ingest_router
from app.ipdr.api.overview_routes import router as overview_router
from app.ipdr.api.geo_routes import router as geo_router
from app.ipdr.api.intel_routes import router as intel_router
from app.ipdr.api.nat_routes import router as nat_router
from app.ipdr.api.search_routes import router as search_router
from app.ipdr.api.subscriber_routes import router as subscriber_router
from app.ipdr.api.security_routes import router as security_router
from app.ipdr.config import Settings, get_settings
from app.ipdr.db import build_engine
from app.ipdr.security.tokens import LocalJwtProvider


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()  # fails fast with ConfigurationError
    auth = LocalJwtProvider(settings.jwt_secret(), settings.JWT_TTL_MINUTES)   # ConfigurationError if no secret
    engine = build_engine(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        engine.dispose()

    app = FastAPI(
        title="IPDR Analysis Module (Stage 1 prototype, not production)",
        version=__version__,
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.engine = engine
    app.state.auth = auth
    app.include_router(health_router)
    app.include_router(security_router)
    app.include_router(nat_router)
    app.include_router(search_router)
    app.include_router(intel_router)
    app.include_router(geo_router)
    app.include_router(subscriber_router)
    app.include_router(anomaly_router)
    app.include_router(export_router)
    app.include_router(ingest_router)
    app.include_router(overview_router)

    # Build the frame-ancestors CSP directive from EMBED_ORIGINS (E22: main-application integration).
    _embed = settings.embed_origins()
    _frame_ancestors = ("'self' " + " ".join(_embed)).strip() if _embed else "'none'"
    _csp = CSP_TEMPLATE.replace("{{frame-ancestors}}", _frame_ancestors)

    @app.middleware("http")
    async def security_headers(request: Request, call_next):
        response = await call_next(request)
        h = response.headers
        h.setdefault("X-Content-Type-Options", "nosniff")
        h.setdefault("Referrer-Policy", "no-referrer")
        # X-Frame-Options is superseded by CSP frame-ancestors; omit it when embedding is allowed so
        # older browsers that honour X-Frame-Options do not block the iframe unexpectedly.
        if not _embed:
            h.setdefault("X-Frame-Options", "DENY")
        if request.url.scheme == "https":                       # SEC-19: only meaningful over TLS
            h.setdefault("Strict-Transport-Security", "max-age=31536000")
        path = request.url.path
        if path.startswith("/api/"):
            h.setdefault("Cache-Control", "no-store")          # subscriber data must not be cached
        elif not path.startswith(("/docs", "/redoc")):         # Swagger UI loads its assets from a CDN (L-42)
            h.setdefault("Content-Security-Policy", _csp)
        return response

    dist = Path(settings.FRONTEND_DIST)
    if (dist / "index.html").is_file():
        # Built web UI on the same origin as the API (no CORS). Mounted last, so API routes take precedence.
        app.mount("/", StaticFiles(directory=dist, html=True), name="frontend")
    return app


# Strict policy for the web UI: only same-origin scripts, styles and API calls; no inline code.
# {{frame-ancestors}} is replaced at startup with 'none' (default) or the allowed embed origins.
CSP_TEMPLATE = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; "
                "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'self'; "
                "frame-ancestors {{frame-ancestors}}")


