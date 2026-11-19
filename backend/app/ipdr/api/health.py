"""Health endpoint: reports API and database status from a live query."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError

from app.ipdr.db import fetch_server_version

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
def health(request: Request) -> JSONResponse:
    engine = request.app.state.engine
    try:
        version = fetch_server_version(engine)
    except SQLAlchemyError as exc:
        # Log the exception class only; driver messages can contain host/user details.
        logger.warning("Database health check failed: %s", type(exc).__name__)
        return JSONResponse(
            status_code=503,
            content={"status": "degraded", "database": "unavailable", "db_version": None},
        )
    return JSONResponse(
        status_code=200,
        content={"status": "ok", "database": "ok", "db_version": version},
    )
