"""D3-01 tower master data: database access (migration ``0004_d3_01``).

Plain data access inside the caller's session/transaction. The database enforces the
history and immutability rules (exclusion constraint, triggers, grants); this module never
works around them.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime
from decimal import Decimal

from sqlalchemy import cast, func, insert, select, text, update
from sqlalchemy.orm import Session

from app.cdr.domain.tower_history import StoredVersion
from app.cdr.importers.tower_csv import RowIssue, TowerRecord
from app.cdr.models.file_object import FileObject
from app.cdr.models.tower import (
    CellTowerVersion,
    GeographyPoint,
    TowerBatchStatus,
    TowerImportBatch,
    TowerImportError,
)

IMPORT_LOCK_KEY = "d3:tower-import"
IMPORTED_STATUSES = (
    TowerBatchStatus.COMPLETED.value,
    TowerBatchStatus.PARTIALLY_COMPLETED.value,
)
# Attributes compared to decide "unchanged" vs "update" (plan 5.4). Provenance columns
# (batch, file, row, source) are deliberately not part of the comparison.
COMPARED_ATTRIBUTES = (
    "operator_code",
    "area_code",
    "latitude",
    "longitude",
    "coordinates_status",
    "azimuth_deg",
    "site_name",
    "address",
    "district",
    "province",
    "telecom_circle",
    "pincode",
)


def _coordinate(value: float | Decimal | None) -> str | None:
    return None if value is None else f"{Decimal(str(value)):.6f}"


def record_attributes(record: TowerRecord, operator_code: str | None) -> dict[str, object]:
    """Canonical comparable attributes of an incoming row."""
    return {
        "operator_code": operator_code,
        "area_code": record.key.area_code,
        "latitude": _coordinate(record.latitude),
        "longitude": _coordinate(record.longitude),
        "coordinates_status": record.coordinates_status,
        "azimuth_deg": record.azimuth_deg,
        "site_name": record.attributes.get("site_name"),
        "address": record.attributes.get("address"),
        "district": record.attributes.get("district"),
        "province": record.attributes.get("province"),
        "telecom_circle": record.attributes.get("telecom_circle"),
        "pincode": record.attributes.get("pincode"),
        "cell_attribution": record.cell_attribution,
    }


def _row_attributes(row: CellTowerVersion) -> dict[str, object]:
    return {
        "operator_code": row.operator_code,
        "area_code": row.area_code,
        "latitude": _coordinate(row.latitude),
        "longitude": _coordinate(row.longitude),
        "coordinates_status": row.coordinates_status,
        "azimuth_deg": row.azimuth_deg,
        "site_name": row.site_name,
        "address": row.address,
        "district": row.district,
        "province": row.province,
        "telecom_circle": row.telecom_circle,
        "pincode": row.pincode,
        "cell_attribution": row.cell_attribution,
    }


def lock_imports(session: Session) -> None:
    """Serialise tower imports (transaction-scoped advisory lock)."""
    session.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(IMPORT_LOCK_KEY, 0))))


def get_batch(session: Session, batch_id: uuid.UUID, *, for_update: bool = False):
    stmt = select(TowerImportBatch).where(TowerImportBatch.batch_id == batch_id)
    if for_update:
        stmt = stmt.with_for_update()
    return session.scalars(stmt).one_or_none()


def file_of(session: Session, file_id: uuid.UUID) -> FileObject | None:
    return session.get(FileObject, file_id)


def completed_duplicate(
    session: Session, import_fingerprint: str, exclude_batch_id: uuid.UUID
) -> uuid.UUID | None:
    """Earliest completed / partially completed batch with the same import fingerprint.

    The fingerprint (owner decision S-2) covers the plaintext SHA-256, effective date,
    identifier format, operator code and source type. Failed, rejected and validate-only
    batches never count.
    """
    return session.scalars(
        select(TowerImportBatch.batch_id)
        .where(
            TowerImportBatch.identifier_format["import_fingerprint"].astext == import_fingerprint,
            TowerImportBatch.status.in_(IMPORTED_STATUSES),
            TowerImportBatch.batch_id != exclude_batch_id,
        )
        .order_by(TowerImportBatch.created_at, TowerImportBatch.batch_id)
        .limit(1)
    ).first()


def stored_versions(session: Session, logical_key: str) -> list[StoredVersion]:
    rows = session.scalars(
        select(CellTowerVersion)
        .where(CellTowerVersion.logical_key == logical_key)
        .order_by(CellTowerVersion.valid_from)
    ).all()
    return [
        StoredVersion(str(r.tower_version_id), r.valid_from, r.valid_to, _row_attributes(r))
        for r in rows
    ]


def add_issue(session: Session, batch_id: uuid.UUID, issue: RowIssue) -> None:
    # raw_row is not stored: row errors carry row, field, code and a fixed message only.
    session.add(
        TowerImportError(
            batch_id=batch_id,
            row_number=issue.row_number,
            field_name=issue.field,
            error_code=issue.code,
            severity=issue.severity,
            message=issue.message,
        )
    )


def close_version(session: Session, tower_version_id: str, valid_to: datetime) -> None:
    result = session.execute(
        update(CellTowerVersion)
        .where(
            CellTowerVersion.tower_version_id == uuid.UUID(tower_version_id),
            CellTowerVersion.valid_to.is_(None),
        )
        .values(valid_to=valid_to)
    )
    if result.rowcount != 1:
        raise RuntimeError("open tower version changed during the import")


def insert_version(
    session: Session,
    *,
    record: TowerRecord,
    batch: TowerImportBatch,
    valid_from: datetime,
    change_type: str,
    supersedes_version_id: str | None,
) -> uuid.UUID:
    key = record.key
    version_id = uuid.uuid4()
    location = None
    if record.latitude is not None and record.longitude is not None:
        # Built from the same rounded values that are stored in latitude/longitude.
        location = cast(
            func.public.ST_SetSRID(
                func.public.ST_MakePoint(record.longitude, record.latitude), 4326
            ),
            GeographyPoint(),
        )
    values: Mapping[str, object] = {
        "tower_version_id": version_id,
        "logical_key": key.logical_key,
        "network_generation": key.generation,
        "mcc": key.mcc,
        "mnc": key.mnc,
        "operator_code": batch.operator_code,
        "area_code_type": key.area_code_type,
        "area_code": key.area_code,
        "cell_id_kind": key.cell_id_kind,
        "cell_identity": key.cell_identity,
        "site_id": key.site_id,
        "local_cell_id": key.local_cell_id,
        "raw_identifier": record.raw_identifier,
        "latitude": record.latitude,
        "longitude": record.longitude,
        "location": location,
        "coordinates_status": record.coordinates_status,
        "site_name": record.attributes.get("site_name"),
        "address": record.attributes.get("address"),
        "district": record.attributes.get("district"),
        "province": record.attributes.get("province"),
        "telecom_circle": record.attributes.get("telecom_circle"),
        "pincode": record.attributes.get("pincode"),
        "azimuth_deg": record.azimuth_deg,
        "cell_attribution": record.cell_attribution,
        "source_type": batch.source_type,
        "source_reference": batch.source_reference,
        "batch_id": batch.batch_id,
        "source_row_number": record.row_number,
        "source_file_id": batch.file_id,
        "valid_from": valid_from,
        "change_type": change_type,
        "supersedes_version_id": (
            uuid.UUID(supersedes_version_id) if supersedes_version_id else None
        ),
        "created_by": batch.requested_by,
    }
    session.execute(insert(CellTowerVersion.__table__).values(**values))
    return version_id


def batch_errors(session: Session, batch_id: uuid.UUID) -> list[TowerImportError]:
    return list(
        session.scalars(
            select(TowerImportError)
            .where(TowerImportError.batch_id == batch_id)
            .order_by(TowerImportError.row_number, TowerImportError.error_id)
        )
    )


def versions_of_batch(session: Session, batch_id: uuid.UUID) -> int:
    return session.scalar(
        text("SELECT count(*) FROM cdr_d3.cell_tower_version WHERE batch_id = :b"),
        {"b": batch_id},
    )
