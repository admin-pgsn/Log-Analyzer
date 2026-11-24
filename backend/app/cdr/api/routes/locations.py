"""Case-scoped location and analysis API: D3-02 .. D3-09 (Phase 1, development).

Identifier queries use POST bodies (Step 7 D-09; DR-13 PENDING): identifiers never appear in
URLs or access logs. Every route is protected with the case from the path (case access, then
authorization); responses mask identifiers unless an audited unmask decision exists.
"""

from __future__ import annotations

from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from app.cdr.api.envelope import map_service_errors, ok
from app.cdr.domain import movement
from app.cdr.core.location_runtime import AppRuntime, runtime_of
from app.cdr.schemas.base import StrictRequest
from app.cdr.security.context import CaseAction, ResourceRef, SecurityContext
from app.cdr.security.dependencies import case_from_path, enforce, protect, services_of
from app.cdr.security.operations import ProtectedOperation as Op
from app.cdr.services.analysis import AnalysisService
from app.cdr.services.locations import Entity, LocationService

router = APIRouter(tags=["locations"])

CASE = case_from_path("case_id")
EventTypeLit = Literal["voice", "sms", "data", "other"]


class EntityIn(StrictRequest):
    kind: Literal["msisdn", "imei", "imsi"]
    value: str = Field(min_length=1, max_length=32)


class Period(StrictRequest):
    time_from: datetime
    time_to: datetime


class TimelineRequest(Period):
    entity: EntityIn
    event_types: list[EventTypeLit] | None = Field(default=None, max_length=4)
    limit: int = Field(default=100, ge=1, le=500)
    cursor: str | None = Field(default=None, max_length=2000)
    unmask: bool = False


class MapRequest(Period):
    entities: list[EntityIn] = Field(default_factory=list, max_length=10)
    generations: list[Literal["2G", "3G", "4G", "5G"]] | None = Field(default=None, max_length=4)


class MovementRequest(Period):
    entity: EntityIn


class CircleArea(StrictRequest):
    type: Literal["circle"]
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    radius_m: float = Field(gt=0, le=50_000)


class BoxArea(StrictRequest):
    type: Literal["bbox"]
    min_lat: float = Field(ge=-90, le=90)
    min_lon: float = Field(ge=-180, le=180)
    max_lat: float = Field(ge=-90, le=90)
    max_lon: float = Field(ge=-180, le=180)


class Vertex(StrictRequest):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class PolygonArea(StrictRequest):
    """User-drawn polygon (D3-07): 3-100 vertices, simple, area <= the largest circle search.
    A repeated closing vertex is accepted; administrative areas still need DR-17."""

    type: Literal["polygon"]
    points: list[Vertex] = Field(min_length=3, max_length=101)


class GeoSearchRequest(Period):
    area: Annotated[CircleArea | BoxArea | PolygonArea, Field(discriminator="type")]
    result: Literal["towers", "events"] = "towers"
    entities: list[EntityIn] = Field(default_factory=list, max_length=10)
    limit: int = Field(default=100, ge=1, le=500)
    offset: int = Field(default=0, ge=0, le=100_000)


class CommonTowersRequest(Period):
    entities: list[EntityIn] = Field(min_length=2, max_length=10)
    level: Literal["cell", "site"] = "site"


class CoLocationRequest(Period):
    entities: list[EntityIn] = Field(min_length=2, max_length=2)
    window_seconds: int = Field(ge=1, le=86_400)  # analyst-supplied; no default (DR-18)
    match: Literal["cell", "site"] = "site"


class AnomalyRequest(Period):
    entities: list[EntityIn] = Field(default_factory=list, max_length=10)
    # Movement rules LA-01 / LA-02 / LA-03: the analyst may give the limits; a limit left empty takes the proposed default
    # (movement.DEFAULTS, reported in the answer as movement_defaults_used).
    max_speed_kmh: float | None = Field(default=None, gt=0, le=3000)
    min_distance_km: float | None = Field(default=None, ge=0, le=20000)
    rapid_change_window_seconds: int | None = Field(default=None, ge=1, le=86_400)
    concurrent_window_seconds: int | None = Field(default=None, ge=0, le=86_400)


class SummaryRequest(Period):
    entities: list[EntityIn] = Field(min_length=1, max_length=10)
    window_seconds: int | None = Field(default=None, ge=1, le=86_400)


def _entities(items: list[EntityIn]) -> list[Entity]:
    return [Entity.parse(e.kind, e.value) for e in items]


def _check_box(area) -> None:
    from app.cdr.api.envelope import invalid
    from app.cdr.domain.geo import polygon_problem

    if isinstance(area, BoxArea) and (area.min_lat >= area.max_lat or area.min_lon >= area.max_lon):
        raise invalid("bbox_invalid")
    if isinstance(area, PolygonArea):
        problem = polygon_problem([(v.latitude, v.longitude) for v in area.points])
        if problem:
            raise invalid(problem)


# ------------------------------------------------------------------ D3-02 map
@router.post("/cases/{case_id}/locations/map")
def location_map(
    case_id: str,
    body: MapRequest,
    ctx: SecurityContext = protect(Op.LOCATION_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: LocationService(runtime).map_view(
            ctx,
            case_id,
            body.time_from,
            body.time_to,
            _entities(body.entities),
            set(body.generations) if body.generations else None,
        )
    )
    return ok(data, case_id=case_id, location=True)


# ------------------------------------------------------------------ D3-03 timeline
@router.post("/cases/{case_id}/locations/timeline")
def location_timeline(
    case_id: str,
    body: TimelineRequest,
    request: Request,
    ctx: SecurityContext = protect(Op.LOCATION_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    if body.unmask:
        # Audited by enforce (identifier.unmasked) before any value is rendered; fail closed.
        enforce(
            services_of(request),
            ctx,
            Op.IDENTIFIER_UNMASK,
            ResourceRef.case(case_id),
            case_action=CaseAction.VIEW,
        )
    events, next_cursor, meta = map_service_errors(
        lambda: LocationService(runtime).timeline(
            ctx,
            case_id,
            Entity.parse(body.entity.kind, body.entity.value),
            body.time_from,
            body.time_to,
            event_types=tuple(body.event_types) if body.event_types else None,
            limit=body.limit,
            cursor=body.cursor,
        )
    )
    return ok(
        events,
        case_id=case_id,
        limit=body.limit,
        next_cursor=next_cursor,
        location=True,
        extra_meta=meta,
    )


# ------------------------------------------------------------------ D3-04 movement
@router.post("/cases/{case_id}/locations/movement")
def location_movement(
    case_id: str,
    body: MovementRequest,
    ctx: SecurityContext = protect(Op.LOCATION_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: LocationService(runtime).movement(
            ctx,
            case_id,
            Entity.parse(body.entity.kind, body.entity.value),
            body.time_from,
            body.time_to,
        )
    )
    return ok(data, case_id=case_id, location=True)


# ------------------------------------------------------------------ D3-07 geographic search
@router.post("/cases/{case_id}/locations/geo-search")
def geo_search(
    case_id: str,
    body: GeoSearchRequest,
    ctx: SecurityContext = protect(Op.LOCATION_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    _check_box(body.area)
    items, next_offset, meta = map_service_errors(
        lambda: LocationService(runtime).geo_search(
            ctx,
            case_id,
            body.area.model_dump(),
            body.time_from,
            body.time_to,
            result=body.result,
            entities=_entities(body.entities),
            limit=body.limit,
            offset=body.offset,
        )
    )
    return ok(
        items,
        case_id=case_id,
        limit=body.limit,
        next_cursor=str(next_offset) if next_offset is not None else None,
        location=True,
        extra_meta=meta,
    )


# ------------------------------------------------------------------ D3-05 / 06 / 08
@router.post("/cases/{case_id}/analysis/common-towers")
def common_towers(
    case_id: str,
    body: CommonTowersRequest,
    ctx: SecurityContext = protect(Op.INDICATOR_RUN, resource=CASE, case_action=CaseAction.ANALYSE),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: AnalysisService(runtime).common_towers(
            ctx, case_id, _entities(body.entities), body.time_from, body.time_to, level=body.level
        )
    )
    return ok(data, case_id=case_id, location=True)


@router.post("/cases/{case_id}/analysis/co-location")
def co_location(
    case_id: str,
    body: CoLocationRequest,
    ctx: SecurityContext = protect(Op.INDICATOR_RUN, resource=CASE, case_action=CaseAction.ANALYSE),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: AnalysisService(runtime).co_location(
            ctx,
            case_id,
            _entities(body.entities),
            body.time_from,
            body.time_to,
            window_seconds=body.window_seconds,
            match=body.match,
        )
    )
    return ok(data, case_id=case_id, location=True)


@router.post("/cases/{case_id}/analysis/anomalies")
def anomalies(
    case_id: str,
    body: AnomalyRequest,
    ctx: SecurityContext = protect(Op.INDICATOR_RUN, resource=CASE, case_action=CaseAction.ANALYSE),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: AnalysisService(runtime).anomalies(
            ctx, case_id, _entities(body.entities), body.time_from, body.time_to,
            movement.MovementParams(
                max_speed_kmh=body.max_speed_kmh, min_distance_km=body.min_distance_km,
                rapid_change_window_seconds=body.rapid_change_window_seconds,
                concurrent_window_seconds=body.concurrent_window_seconds,
            ),
        )
    )
    return ok(data, case_id=case_id, location=True)


# ------------------------------------------------------------------ D3-09 summary
@router.post("/cases/{case_id}/summary")
def summary(
    case_id: str,
    body: SummaryRequest,
    request: Request,
    ctx: SecurityContext = protect(Op.SUMMARY_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    _optional(request, ctx, case_id)
    data = map_service_errors(
        lambda: AnalysisService(runtime).summary(
            ctx,
            case_id,
            _entities(body.entities),
            body.time_from,
            body.time_to,
            window_seconds=body.window_seconds,
        )
    )
    return ok(data, case_id=case_id, location=True)


def _optional(request: Request, ctx: SecurityContext, case_id: str) -> None:
    """Ask (but do not require) the analysis decision used by the summary's derived parts."""
    from app.cdr.security.dependencies import SecurityApiError

    try:
        enforce(
            services_of(request),
            ctx,
            Op.INDICATOR_RUN,
            ResourceRef.case(case_id),
            case_action=CaseAction.ANALYSE,
        )
    except SecurityApiError:
        pass  # derived analyses are then reported as not_permitted
