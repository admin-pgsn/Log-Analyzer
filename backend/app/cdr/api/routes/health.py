from fastapi import APIRouter, Response, status

from app.cdr.db import health as db_health
from app.cdr.schemas.health import DatabaseHealthResponse, HealthResponse

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Liveness check")
def health() -> HealthResponse:
    """Returns 200 while the API process is running. Does not touch the database."""
    return HealthResponse(status="ok")


@router.get(
    "/health/db",
    response_model=DatabaseHealthResponse,
    summary="Database connectivity check",
    responses={status.HTTP_503_SERVICE_UNAVAILABLE: {"model": DatabaseHealthResponse}},
)
def database_health(response: Response) -> DatabaseHealthResponse:
    """Returns 200 when PostgreSQL is reachable with the application role, otherwise 503.
    The failure reason is logged server-side and intentionally not returned."""
    if db_health.check_database() is db_health.DatabaseStatus.OK:
        return DatabaseHealthResponse(status="ok", database="connected")
    response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return DatabaseHealthResponse(status="unavailable", database="unavailable")
