"""FastAPI application assembly – Developer 2: CDR Search & Communication Analysis.

Business logic lives in app/services, SQL in app/repositories, HTTP routing
in app/api. This module only wires them together.
"""

import logging

import psycopg
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import (
    anomalies, audit, behaviour, contacts, devices, frequency, graph, imports, labels, links, merge, report, search,
)
from app.config import get_settings
from app.db import get_connection
from app.integrations.geo import GeoUnavailableError
from app.services.search_service import NotFoundError
from app.utils.msisdn import supported_rule_versions

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("cdr.api")

settings = get_settings()

app = FastAPI(
    title="CDR Search and Communication Analysis API",
    description=(
        "Developer 2 – Search and Communication Analysis.\n\n"
        "All data endpoints are scoped by the required `case_id` query parameter. "
        "Associations and indicators are observations from CDR records, not proof of identity "
        "or wrongdoing. Every analytical result carries the supporting record ids."
    ),
    version="2.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
    expose_headers=["Content-Disposition", "X-Total-Matching", "X-Exported-Rows", "X-Auth-Mode"],
)


@app.middleware("http")
async def auth_mode_header(request: Request, call_next):
    response = await call_next(request)
    response.headers["X-Auth-Mode"] = settings.auth_mode
    return response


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


@app.exception_handler(psycopg.Error)
async def db_error_handler(request: Request, exc: psycopg.Error):
    logger.exception("Database error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "A database error occurred. See server logs."})


@app.exception_handler(Exception)
async def unhandled_error_handler(request: Request, exc: Exception):
    logger.exception("Unhandled error on %s", request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Internal server error."})


# ------------------------------------------------------------------- routes
@app.get("/health", tags=["Health"])
def health_check():
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return {"status": "healthy", "database": "connected", "auth_mode": settings.auth_mode}
    except Exception:
        logger.exception("Health check failed")
        raise HTTPException(status_code=500, detail="Database connection failed")


@app.get("/api/profile", tags=["Health"])
def country_profile():
    """Deployment profile for the UI (not case data, no secrets): display time zone and label
    (stored instants are UTC), the active MSISDN rule and the rules the API understands."""
    return {
        "display_timezone": settings.timezone_name,
        "display_timezone_label": settings.timezone_label,
        "msisdn_rule_version": settings.msisdn_rule_version,
        "supported_msisdn_rules": list(supported_rule_versions()),
        "cdr_source": settings.cdr_source,
    }


for module in (imports, search, graph, links, frequency, contacts, behaviour, devices, anomalies, audit, labels, merge, report):
    app.include_router(module.router)
