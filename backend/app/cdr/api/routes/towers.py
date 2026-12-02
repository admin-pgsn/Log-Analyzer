"""D3-01 tower master data API (Phase 1, development; operation ids PROPOSED).

* ``GET  /towers`` (+ filters, ``as_of``, keyset paging) - register
* ``GET  /towers/{id}``, ``/towers/{id}/history``, ``/towers/{id}/verifications``
* ``GET  /towers/history?logical_key=`` - all versions of one logical tower (Step B)
* ``POST /towers/{id}/verifications`` - verification workflow (``cdr.d3.tower.verify``)
* ``POST /towers/import`` - CSV or XLSX upload as the raw request body (no multipart
  dependency); parameters in the query string; Step 5 intake + quarantine; optional
  ``column_map`` JSON (Step D) stored write-once with the batch
* ``GET  /towers/imports``, ``/towers/imports/{batch_id}``, ``/towers/imports/{batch_id}/errors``
* ``POST /towers/imports/{batch_id}/release|reject`` (``cdr.d3.upload.review``, two-person rule)
* ``POST /towers/imports/{batch_id}/resume`` (``cdr.d3.tower.import``)
* ``POST|GET /towers/imports/{batch_id}/source-verifications`` - independent integrity check of
  the stored source file (``cdr.d3.tower.verify``; verifier != uploader) and its history (read)
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import Field
from starlette.concurrency import run_in_threadpool

from app.cdr.api.envelope import invalid, map_service_errors, ok
from app.cdr.importers import tower_csv
from app.cdr.core.location_runtime import AppRuntime, runtime_of
from app.cdr.schemas.base import StrictRequest
from app.cdr.security.context import SecurityContext
from app.cdr.security.dependencies import protect
from app.cdr.security.operations import ProtectedOperation as Op
from app.cdr.services.evidence import EvidenceService
from app.cdr.services.tower_import import ImportParameters
from app.cdr.services.towers import TowerFilters, TowerService

router = APIRouter(tags=["towers"])

READ = protect(Op.TOWER_READ)
DEFAULT_LIMIT = 50


class ReviewDecision(StrictRequest):
    note: str = Field(min_length=3, max_length=1000)


class VerificationRequest(StrictRequest):
    status: Literal["unverified", "verified", "disputed", "retired"]
    note: str = Field(min_length=3, max_length=1000)
    evidence_reference: str | None = Field(default=None, max_length=128)


def _towers(runtime: AppRuntime) -> TowerService:
    return TowerService(runtime.sessions)


# ------------------------------------------------------------------ imports (declared first)
@router.post("/towers/import", status_code=202)
async def submit_import(
    request: Request,
    source_type: Annotated[
        Literal["operator_list", "regulator", "field_survey", "manual"], Query()
    ],
    effective_from: Annotated[datetime, Query()],
    filename: Annotated[str, Query(min_length=5, max_length=200)],
    area_code_base: Annotated[Literal["dec", "hex"], Query()] = "dec",
    cell_identity_base: Annotated[Literal["dec", "hex"], Query()] = "dec",
    gnb_id_bits: Annotated[int | None, Query(ge=22, le=32)] = None,
    operator_code: Annotated[str | None, Query(max_length=16)] = None,
    validate_only: Annotated[bool, Query()] = False,
    column_map: Annotated[str | None, Query()] = None,
    ctx: SecurityContext = protect(Op.TOWER_IMPORT),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    mapping = _column_map(column_map)  # checked before the body is read (Step D)
    limit = tower_csv.MAX_BYTES
    declared = request.headers.get("content-length")
    declared_size = int(declared) if declared and declared.isdigit() else None
    parts: list[bytes] = []
    size = 0
    async for chunk in request.stream():
        parts.append(chunk)
        size += len(chunk)
        if size > limit:  # stop reading; the service records and refuses (F-1)
            break
    data = b"".join(parts)

    def call():
        parameters = ImportParameters(
            file_format="xlsx" if filename.lower().endswith(".xlsx") else "csv",
            source_type=source_type,
            effective_from=effective_from,
            area_code_base=area_code_base,
            cell_identity_base=cell_identity_base,
            gnb_id_bits=gnb_id_bits,
            operator_code=operator_code,
            column_map=mapping,
        )
        return runtime.tower_import.submit(
            ctx,
            [data],
            filename=filename,
            declared_media_type=request.headers.get("content-type"),
            parameters=parameters,
            validate_only=validate_only,
            declared_size=declared_size,
        )

    result = await run_in_threadpool(map_service_errors, call)
    return ok(_batch(result))


MAX_COLUMN_MAP_CHARS = 2000


def _no_duplicate_keys(pairs: list[tuple[str, object]]) -> dict:
    keys = [key for key, _value in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _column_map(text: str | None) -> dict[str, str] | None:
    """Step D: one JSON object ``{standard column: source header}``; fixed 400 codes only."""
    if text is None:
        return None
    if len(text) > MAX_COLUMN_MAP_CHARS:
        raise invalid("invalid_column_map")
    try:
        raw = json.loads(text, object_pairs_hook=_no_duplicate_keys)
    except (ValueError, RecursionError):  # malformed, repeated key or deep nesting; never echoed
        raise invalid("invalid_column_map") from None
    if not isinstance(raw, dict):  # e.g. "null" must not silently mean "no mapping"
        raise invalid("invalid_column_map")
    try:
        return tower_csv.normalise_column_map(raw)
    except tower_csv.TowerFileError as exc:
        raise invalid(exc.code) from None


def _batch(result) -> dict:
    return {
        "batch_id": str(result.batch_id),
        "file_id": str(result.file_id),
        "status": result.status,
        "failure_reason": result.failure_reason,
        "duplicate_of_batch_id": (
            str(result.duplicate_of_batch_id) if result.duplicate_of_batch_id else None
        ),
        "counts": result.counts,
    }


@router.get("/towers/imports")
def list_imports(
    limit: Annotated[int, Query(ge=1, le=200)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=400)] = None,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    items, next_cursor = map_service_errors(
        lambda: _towers(runtime).batches(ctx, limit=limit, cursor=cursor)
    )
    return ok(items, limit=limit, next_cursor=next_cursor)


@router.get("/towers/imports/{batch_id}")
def get_import(
    batch_id: uuid.UUID, ctx: SecurityContext = READ, runtime: AppRuntime = Depends(runtime_of)
) -> dict:
    return ok(_batch(map_service_errors(lambda: runtime.tower_import.get_result(ctx, batch_id))))


@router.get("/towers/imports/{batch_id}/errors")
def get_import_errors(
    batch_id: uuid.UUID, ctx: SecurityContext = READ, runtime: AppRuntime = Depends(runtime_of)
) -> dict:
    def call():
        runtime.tower_import.get_result(ctx, batch_id)  # 404 for an unknown batch
        return runtime.tower_import.errors(ctx, batch_id)

    return ok(map_service_errors(call))


@router.post("/towers/imports/{batch_id}/release")
def release_import(
    batch_id: uuid.UUID,
    body: ReviewDecision,
    ctx: SecurityContext = protect(Op.UPLOAD_REVIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        _batch(
            map_service_errors(lambda: runtime.tower_import.release(ctx, batch_id, note=body.note))
        )
    )


@router.post("/towers/imports/{batch_id}/reject")
def reject_import(
    batch_id: uuid.UUID,
    body: ReviewDecision,
    ctx: SecurityContext = protect(Op.UPLOAD_REVIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        _batch(
            map_service_errors(lambda: runtime.tower_import.reject(ctx, batch_id, note=body.note))
        )
    )


@router.post("/towers/imports/{batch_id}/resume")
def resume_import(
    batch_id: uuid.UUID,
    ctx: SecurityContext = protect(Op.TOWER_IMPORT),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(_batch(map_service_errors(lambda: runtime.tower_import.resume_import(ctx, batch_id))))


# ------------------------------------------------------------------ register
MAX_SITE_ID = 4_294_967_295  # gNB ID up to 32 bits (largest derived site id, tower_key)


def _bbox(
    min_lat: float | None, min_lon: float | None, max_lat: float | None, max_lon: float | None
) -> tuple[float, float, float, float] | None:
    """Bounding box (Step C): all four or none; in range; min below max. Fixed codes only."""
    box = (min_lat, min_lon, max_lat, max_lon)
    if all(v is None for v in box):
        return None
    if any(v is None for v in box):
        raise invalid("bbox_incomplete")
    in_range = all(-90 <= v <= 90 for v in (min_lat, max_lat)) and all(
        -180 <= v <= 180 for v in (min_lon, max_lon)
    )  # False for NaN / infinity as well
    if not in_range or min_lat >= max_lat or min_lon >= max_lon:  # same rule as geo-search
        raise invalid("bbox_invalid")
    return min_lat, min_lon, max_lat, max_lon


@router.get("/towers")
def list_towers(
    generation: Annotated[Literal["2G", "3G", "4G", "5G"] | None, Query()] = None,
    mcc: Annotated[str | None, Query(pattern=r"^\d{3}$")] = None,
    mnc: Annotated[str | None, Query(pattern=r"^\d{2,3}$")] = None,
    area_code: Annotated[int | None, Query(ge=0, le=16777215)] = None,
    cell_identity: Annotated[int | None, Query(ge=0, le=68719476735)] = None,
    operator_code: Annotated[str | None, Query(max_length=16)] = None,
    district: Annotated[str | None, Query(max_length=64)] = None,
    verification_status: Annotated[
        Literal["unverified", "verified", "disputed", "retired"] | None, Query()
    ] = None,
    site_id: Annotated[int | None, Query(ge=0, le=MAX_SITE_ID)] = None,
    site_name: Annotated[str | None, Query(min_length=1, max_length=128)] = None,
    min_lat: Annotated[float | None, Query()] = None,
    min_lon: Annotated[float | None, Query()] = None,
    max_lat: Annotated[float | None, Query()] = None,
    max_lon: Annotated[float | None, Query()] = None,
    as_of: Annotated[datetime | None, Query()] = None,
    near_lat: Annotated[float | None, Query(ge=-90, le=90)] = None,
    near_lon: Annotated[float | None, Query(ge=-180, le=180)] = None,
    radius_m: Annotated[float | None, Query(gt=0, le=100_000)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=400)] = None,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    if as_of is not None and (as_of.tzinfo is None or as_of.utcoffset() is None):
        raise invalid("as_of_without_offset")
    near = (near_lat, near_lon, radius_m)
    if any(v is not None for v in near) and not all(v is not None for v in near):
        raise invalid("near_incomplete")
    bbox = _bbox(min_lat, min_lon, max_lat, max_lon)
    if bbox is not None and any(v is not None for v in near):
        raise invalid("area_conflict")
    filters = TowerFilters(
        generation=generation,
        mcc=mcc,
        mnc=mnc,
        area_code=area_code,
        cell_identity=cell_identity,
        operator_code=operator_code,
        district=district,
        verification_status=verification_status,
        site_id=site_id,
        site_name=site_name,
        as_of=as_of,
        near_lat=near_lat,
        near_lon=near_lon,
        radius_m=radius_m,
        bbox=bbox,
    )
    items, next_cursor = map_service_errors(
        lambda: _towers(runtime).search(ctx, filters, limit=limit, cursor=cursor)
    )
    return ok(items, limit=limit, next_cursor=next_cursor, location=True)


# Declared BEFORE every ``/towers/{tower_version_id}`` route: otherwise "history" would be
# captured as a tower_version_id and refused as an invalid UUID (D3-01 Step B).
@router.get("/towers/history")
def get_tower_history_by_key(
    logical_key: Annotated[str, Query()],
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    # No Query(max_length): every malformed or over-length key gets the same fixed code
    # (``invalid_logical_key``) from the service; the value is never echoed.
    return ok(map_service_errors(lambda: _towers(runtime).history_by_key(ctx, logical_key)))


@router.get("/towers/{tower_version_id}")
def get_tower(
    tower_version_id: uuid.UUID,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        map_service_errors(lambda: _towers(runtime).get(ctx, tower_version_id)), location=True
    )


@router.get("/towers/{tower_version_id}/history")
def get_tower_history(
    tower_version_id: uuid.UUID,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(map_service_errors(lambda: _towers(runtime).history(ctx, tower_version_id)))


@router.get("/towers/{tower_version_id}/verifications")
def get_tower_verifications(
    tower_version_id: uuid.UUID,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(map_service_errors(lambda: _towers(runtime).verifications(ctx, tower_version_id)))


@router.post("/towers/{tower_version_id}/verifications")
def verify_tower(
    tower_version_id: uuid.UUID,
    body: VerificationRequest,
    ctx: SecurityContext = protect(Op.TOWER_VERIFY),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        map_service_errors(
            lambda: _towers(runtime).verify(
                ctx,
                tower_version_id,
                status=body.status,
                note=body.note,
                evidence_reference=body.evidence_reference,
            )
        )
    )


# ------------------------------------------------------------------ source file verification (O8)
@router.post("/towers/imports/{batch_id}/source-verifications", status_code=201)
def verify_source_file(
    batch_id: uuid.UUID,
    ctx: SecurityContext = protect(Op.TOWER_VERIFY),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    """Independent integrity check of the batch's stored source file (verifier != uploader)."""
    return ok(
        map_service_errors(lambda: EvidenceService(runtime).verify_tower_source(ctx, batch_id))
    )


@router.get("/towers/imports/{batch_id}/source-verifications")
def source_file_verifications(
    batch_id: uuid.UUID,
    ctx: SecurityContext = READ,
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        map_service_errors(lambda: EvidenceService(runtime).tower_source_history(ctx, batch_id))
    )
