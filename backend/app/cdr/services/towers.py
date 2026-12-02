"""D3-01 tower master data: register (search, as-of), version history and verification.

Reads need ``cdr.d3.tower.read``; verification needs ``cdr.d3.tower.verify`` (Step 7
decisions, tower data is not case data). The verifier's effective human identity must
differ from the version's uploader (``created_by``) for every status change (403).
Verification changes go through the
``cell_tower_version`` verification columns only; the database trigger writes every change
to ``cell_tower_verification_log`` and sets ``verified_at`` (migration 0004).
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from sqlalchemy import Float, and_, cast, func, or_, select
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.domain.tower_key import is_logical_key
from app.cdr.models.tower import (
    CellTowerVerificationLog,
    CellTowerVersion,
    GeographyPoint,
    TowerImportBatch,
)
from app.cdr.outbox.writer import append_event
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.tower_import import TowerImportDenied, TowerImportRefused, _human, _require

MAX_LIMIT = 200
VERIFICATION_STATUSES = ("unverified", "verified", "disputed", "retired")
REF_PATTERN = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")


class TowerVerificationEvent(StrEnum):
    CHANGED = "tower.verification.changed"  # audit event (PROPOSED name, plan 5.4)


@dataclass(frozen=True)
class TowerFilters:
    generation: str | None = None
    mcc: str | None = None
    mnc: str | None = None
    area_code: int | None = None
    cell_identity: int | None = None
    operator_code: str | None = None
    district: str | None = None
    verification_status: str | None = None
    site_id: int | None = None  # exact (Step C)
    site_name: str | None = None  # case-insensitive exact (Step C)
    as_of: datetime | None = None
    near_lat: float | None = None
    near_lon: float | None = None
    radius_m: float | None = None
    bbox: tuple[float, float, float, float] | None = None  # min_lat, min_lon, max_lat, max_lon


def tower_dict(row: CellTowerVersion) -> dict:
    return {
        "tower_version_id": str(row.tower_version_id),
        "logical_key": row.logical_key,
        "network_generation": row.network_generation,
        "mcc": row.mcc,
        "mnc": row.mnc,
        "operator_code": row.operator_code,
        "area_code_type": row.area_code_type,
        "area_code": row.area_code,
        "cell_id_kind": row.cell_id_kind,
        "cell_identity": row.cell_identity,
        "site_id": row.site_id,
        "local_cell_id": row.local_cell_id,
        "latitude": float(row.latitude) if row.latitude is not None else None,
        "longitude": float(row.longitude) if row.longitude is not None else None,
        "coordinates_status": row.coordinates_status,
        "site_name": row.site_name,
        "address": row.address,
        "district": row.district,
        "province": row.province,
        "telecom_circle": row.telecom_circle,
        "pincode": row.pincode,
        "azimuth_deg": row.azimuth_deg,
        "source_type": row.source_type,
        "batch_id": str(row.batch_id) if row.batch_id else None,
        "source_file_id": str(row.source_file_id) if row.source_file_id else None,
        "source_row_number": row.source_row_number,
        "verification_status": row.verification_status,
        "verified_by": row.verified_by,
        "verified_at": row.verified_at.isoformat() if row.verified_at else None,
        "valid_from": row.valid_from.isoformat(),
        "valid_to": row.valid_to.isoformat() if row.valid_to else None,
        "change_type": row.change_type,
        "supersedes_version_id": (
            str(row.supersedes_version_id) if row.supersedes_version_id else None
        ),
    }


def _versions_of(session: Session, logical_key: str) -> list[dict]:
    """Every version of one logical tower, oldest first (shared by both history lookups)."""
    rows = session.scalars(
        select(CellTowerVersion)
        .where(CellTowerVersion.logical_key == logical_key)
        .order_by(CellTowerVersion.valid_from)
    )
    return [tower_dict(r) for r in rows]


def _encode_cursor(values: list) -> str:
    raw = json.dumps(values, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def _decode_cursor(cursor: str, size: int) -> list:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        values = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (ValueError, TypeError):
        raise TowerImportRefused("invalid_cursor") from None
    if not isinstance(values, list) or len(values) != size:
        raise TowerImportRefused("invalid_cursor")
    return values


class TowerService:
    def __init__(self, sessions: sessionmaker[Session]) -> None:
        self._sessions = sessions

    # ------------------------------------------------------------------ register
    def search(
        self, ctx: SecurityContext, filters: TowerFilters, *, limit: int, cursor: str | None
    ) -> tuple[list[dict], str | None]:
        _require(ctx, ProtectedOperation.TOWER_READ)
        limit = max(1, min(limit, MAX_LIMIT))
        t = CellTowerVersion
        stmt = select(t)
        if filters.as_of is not None:
            stmt = stmt.where(
                t.valid_from <= filters.as_of, or_(t.valid_to.is_(None), t.valid_to > filters.as_of)
            )
        else:
            stmt = stmt.where(t.valid_to.is_(None))  # current versions
        for column, value in (
            (t.network_generation, filters.generation),
            (t.mcc, filters.mcc),
            (t.mnc, filters.mnc),
            (t.area_code, filters.area_code),
            (t.cell_identity, filters.cell_identity),
            (t.operator_code, filters.operator_code),
            (t.district, filters.district),
            (t.verification_status, filters.verification_status),
            (t.site_id, filters.site_id),
        ):
            if value is not None:
                stmt = stmt.where(column == value)
        if filters.site_name is not None:
            # Case-insensitive EXACT match; lower() on both sides so PostgreSQL decides case.
            stmt = stmt.where(func.lower(t.site_name) == func.lower(filters.site_name))
        if filters.bbox is not None:
            min_lat, min_lon, max_lat, max_lon = filters.bbox
            stmt = stmt.where(
                t.latitude.between(min_lat, max_lat), t.longitude.between(min_lon, max_lon)
            )
        if filters.near_lat is not None and filters.near_lon is not None and filters.radius_m:
            point = cast(
                func.public.ST_SetSRID(
                    func.public.ST_MakePoint(
                        cast(filters.near_lon, Float), cast(filters.near_lat, Float)
                    ),
                    4326,
                ),
                GeographyPoint(),
            )
            stmt = stmt.where(func.public.ST_DWithin(t.location, point, filters.radius_m))
        if cursor:
            key, valid_from = _decode_cursor(cursor, 2)
            stmt = stmt.where(
                or_(
                    t.logical_key > key,
                    and_(t.logical_key == key, t.valid_from > datetime.fromisoformat(valid_from)),
                )
            )
        stmt = stmt.order_by(t.logical_key, t.valid_from).limit(limit + 1)
        with self._sessions() as session:
            rows = list(session.scalars(stmt))
        more = len(rows) > limit
        rows = rows[:limit]
        next_cursor = (
            _encode_cursor([rows[-1].logical_key, rows[-1].valid_from.isoformat()])
            if more and rows
            else None
        )
        return [tower_dict(r) for r in rows], next_cursor

    def get(self, ctx: SecurityContext, tower_version_id: uuid.UUID) -> dict:
        _require(ctx, ProtectedOperation.TOWER_READ)
        with self._sessions() as session:
            row = session.get(CellTowerVersion, tower_version_id)
            if row is None:
                raise TowerImportRefused("tower_not_found")
            return tower_dict(row)

    def history(self, ctx: SecurityContext, tower_version_id: uuid.UUID) -> list[dict]:
        """All versions of the logical tower of ``tower_version_id``, oldest first."""
        _require(ctx, ProtectedOperation.TOWER_READ)
        with self._sessions() as session:
            row = session.get(CellTowerVersion, tower_version_id)
            if row is None:
                raise TowerImportRefused("tower_not_found")
            return _versions_of(session, row.logical_key)

    def history_by_key(self, ctx: SecurityContext, logical_key: str) -> list[dict]:
        """All versions of the logical tower ``logical_key``, oldest first (D3-01 Step B).

        The key must be canonical (:func:`is_logical_key`) - ``invalid_logical_key`` otherwise,
        checked before any database access; a key with no versions is ``tower_not_found``.
        """
        _require(ctx, ProtectedOperation.TOWER_READ)
        if not is_logical_key(logical_key):
            raise TowerImportRefused("invalid_logical_key")
        with self._sessions() as session:
            versions = _versions_of(session, logical_key)
        if not versions:
            raise TowerImportRefused("tower_not_found")
        return versions

    def verifications(self, ctx: SecurityContext, tower_version_id: uuid.UUID) -> list[dict]:
        _require(ctx, ProtectedOperation.TOWER_READ)
        with self._sessions() as session:
            if session.get(CellTowerVersion, tower_version_id) is None:
                raise TowerImportRefused("tower_not_found")
            rows = session.scalars(
                select(CellTowerVerificationLog)
                .where(CellTowerVerificationLog.tower_version_id == tower_version_id)
                .order_by(CellTowerVerificationLog.log_id)
            )
            return [
                {
                    "log_id": r.log_id,
                    "old_status": r.old_status,
                    "new_status": r.new_status,
                    "note": r.note,
                    "actor": r.actor,
                    "recorded_at": r.recorded_at.isoformat(),
                }
                for r in rows
            ]

    def batches(
        self, ctx: SecurityContext, *, limit: int, cursor: str | None
    ) -> tuple[list[dict], str | None]:
        _require(ctx, ProtectedOperation.TOWER_READ)
        limit = max(1, min(limit, MAX_LIMIT))
        b = TowerImportBatch
        stmt = select(b)
        if cursor:
            created, batch_id = _decode_cursor(cursor, 2)
            created_at = datetime.fromisoformat(created)
            stmt = stmt.where(
                or_(
                    b.created_at < created_at,
                    and_(b.created_at == created_at, b.batch_id < uuid.UUID(batch_id)),
                )
            )
        stmt = stmt.order_by(b.created_at.desc(), b.batch_id.desc()).limit(limit + 1)
        with self._sessions() as session:
            rows = list(session.scalars(stmt))
        more = len(rows) > limit
        rows = rows[:limit]
        items = [
            {
                "batch_id": str(r.batch_id),
                "file_id": str(r.file_id),
                "status": r.status,
                "validate_only": bool((r.identifier_format or {}).get("validate_only")),
                "source_type": r.source_type,
                "operator_code": r.operator_code,
                "effective_from": r.effective_from.isoformat(),
                "requested_by": r.requested_by,
                "created_at": r.created_at.isoformat(),
                "completed_at": r.completed_at.isoformat() if r.completed_at else None,
                "failure_reason": r.failure_reason,
                "duplicate_of_batch_id": (
                    str(r.duplicate_of_batch_id) if r.duplicate_of_batch_id else None
                ),
                "counts": {
                    "total": r.count_total,
                    "accepted": r.count_accepted,
                    "rejected": r.count_rejected,
                    "warnings": r.count_warnings,
                    "new_versions": r.count_new_versions,
                    "closed_versions": r.count_closed_versions,
                    "unchanged": r.count_unchanged,
                },
            }
            for r in rows
        ]
        next_cursor = (
            _encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].batch_id)])
            if more and rows
            else None
        )
        return items, next_cursor

    # ------------------------------------------------------------------ verification
    def verify(
        self,
        ctx: SecurityContext,
        tower_version_id: uuid.UUID,
        *,
        status: str,
        note: str,
        evidence_reference: str | None = None,
    ) -> dict:
        actor, via = _human(ctx, ProtectedOperation.TOWER_VERIFY)
        if status not in VERIFICATION_STATUSES:
            raise TowerImportRefused("invalid_verification_status")
        if not isinstance(note, str) or not 3 <= len(note.strip()) <= 1000:
            raise TowerImportRefused("verification_note_required")
        if evidence_reference is not None and not REF_PATTERN.match(evidence_reference):
            raise TowerImportRefused("invalid_evidence_reference")
        text_note = note.strip()
        if evidence_reference:
            text_note = f"[evidence:{evidence_reference}] {text_note}"
        with self._sessions.begin() as session:
            row = session.get(CellTowerVersion, tower_version_id, with_for_update=True)
            if row is None:
                raise TowerImportRefused("tower_not_found")
            # Separation of duties (D3-01 Step A, approved 2026-11-09): the effective human
            # verifier must differ from the uploader of this version (``created_by`` =
            # batch ``requested_by``), for every status change. Refused before any column is
            # changed, so no UPDATE, no trigger-written log row and no audit event.
            if actor == row.created_by:
                raise TowerImportDenied("the uploader cannot verify their own tower version")
            old = row.verification_status
            if old == status and row.verification_note == text_note and row.verified_by == actor:
                raise TowerImportRefused("verification_unchanged")
            row.verification_status = status
            row.verified_by = actor
            row.verification_note = text_note
            session.flush()
            append_event(
                session,
                event_type=TowerVerificationEvent.CHANGED,  # type: ignore[arg-type]
                aggregate_key=f"tower:{row.logical_key}",
                actor=actor,
                target_type="cell_tower_version",
                target_id=str(tower_version_id),
                details={
                    "old_status": old,
                    "new_status": status,
                    "evidence_reference": evidence_reference,
                    "via_service": via,
                },
            )
            session.refresh(row)
            return tower_dict(row)


__all__ = ["TowerFilters", "TowerImportDenied", "TowerImportRefused", "TowerService"]
