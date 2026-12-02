"""Liveness endpoint (unauthenticated, returns no case data)."""

from __future__ import annotations

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.cdr.core.location_config import __version__
from app.cdr.core.location_config import SERVICE_NAME, Settings

router = APIRouter(tags=["health"])


class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    sample_data_mode: bool


@router.get("/d3/health", response_model=HealthResponse)
async def health(request: Request) -> HealthResponse:
    settings: Settings = request.app.state.settings
    return HealthResponse(
        status="ok",
        service=SERVICE_NAME,
        version=__version__,
        sample_data_mode=not settings.is_production,
    )
