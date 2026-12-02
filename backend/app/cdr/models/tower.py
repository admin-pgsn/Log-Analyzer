"""D3-01 tower master data tables (migration ``0004_d3_01``; plan section 5.4).

* ``tower_import_batch`` - one import of one tower file (Step 5 quarantine file).
* ``tower_import_error`` - row errors/warnings of a batch (append-only).
* ``cell_tower_version`` - one row per version of a logical tower, never overwritten. No
  overlapping validity per logical key: ``EXCLUDE USING gist (logical_key WITH =, validity
  WITH &&)`` (DR-09, approved 2026-11-08; ``btree_gist`` in schema ``cdr_d3``).
* ``cell_tower_verification_log`` - every verification change (append-only, written by a
  trigger only).

``location`` is raw SQL ``geography(Point,4326)`` (DR-02, approved 2026-11-08: no
GeoAlchemy2). CHECK constraints, the exclusion constraint and the immutability triggers live
in the migration; this module mirrors the columns, keys and indexes.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CHAR,
    BigInteger,
    Computed,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    Integer,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSTZRANGE
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import UserDefinedType

from app.cdr.db.location_base import Base


class GeographyPoint(UserDefinedType):
    """PostGIS ``geography(Point,4326)`` without GeoAlchemy2 (DR-02)."""

    cache_ok = True

    def get_col_spec(self, **kw) -> str:  # noqa: ANN003
        return "public.geography(Point,4326)"


class TowerBatchStatus(StrEnum):
    AWAITING_RELEASE = "awaiting_release"
    VALIDATING = "validating"
    VALIDATED_ONLY = "validated_only"
    PROCESSING = "processing"
    COMPLETED = "completed"
    PARTIALLY_COMPLETED = "partially_completed"
    FAILED = "failed"
    REJECTED_DUPLICATE = "rejected_duplicate"
    REJECTED_CONTENT = "rejected_content"


class TowerSourceType(StrEnum):
    OPERATOR_LIST = "operator_list"
    REGULATOR = "regulator"
    FIELD_SURVEY = "field_survey"
    MANUAL = "manual"


class VerificationStatus(StrEnum):
    UNVERIFIED = "unverified"
    VERIFIED = "verified"
    DISPUTED = "disputed"
    RETIRED = "retired"


class TowerChangeType(StrEnum):
    INITIAL = "initial"
    UPDATE = "update"
    RETIREMENT = "retirement"


class TowerImportBatch(Base):
    __tablename__ = "tower_import_batch"

    batch_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, ForeignKey("cdr_d3.d3_file_object.file_id"))
    source_type: Mapped[str] = mapped_column(String(24))
    source_reference: Mapped[str | None] = mapped_column(String(255))
    operator_code: Mapped[str | None] = mapped_column(String(16))
    identifier_format: Mapped[dict] = mapped_column(JSONB)
    effective_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    status: Mapped[str] = mapped_column(
        String(24), server_default=TowerBatchStatus.AWAITING_RELEASE.value
    )
    duplicate_of_batch_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cdr_d3.tower_import_batch.batch_id")
    )
    count_total: Mapped[int] = mapped_column(Integer, server_default="0")
    count_accepted: Mapped[int] = mapped_column(Integer, server_default="0")
    count_rejected: Mapped[int] = mapped_column(Integer, server_default="0")
    count_warnings: Mapped[int] = mapped_column(Integer, server_default="0")
    count_new_versions: Mapped[int] = mapped_column(Integer, server_default="0")
    count_closed_versions: Mapped[int] = mapped_column(Integer, server_default="0")
    count_unchanged: Mapped[int] = mapped_column(Integer, server_default="0")
    failure_reason: Mapped[str | None] = mapped_column(String(64))
    requested_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    __table_args__ = (
        UniqueConstraint("batch_id", "file_id"),
        Index("ix_tower_import_batch_file_id", "file_id"),
    )


class TowerImportError(Base):
    __tablename__ = "tower_import_error"

    error_id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cdr_d3.tower_import_batch.batch_id")
    )
    row_number: Mapped[int] = mapped_column(Integer)
    field_name: Mapped[str] = mapped_column(String(64))
    error_code: Mapped[str] = mapped_column(String(48))
    severity: Mapped[str] = mapped_column(String(8))
    message: Mapped[str] = mapped_column(String(500))
    raw_row: Mapped[dict | None] = mapped_column(JSONB)
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index("ix_tower_import_error_batch_id_row_number", "batch_id", "row_number"),)


class CellTowerVersion(Base):
    __tablename__ = "cell_tower_version"

    tower_version_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    logical_key: Mapped[str] = mapped_column(String(96))
    network_generation: Mapped[str] = mapped_column(String(2))
    mcc: Mapped[str] = mapped_column(CHAR(3))
    mnc: Mapped[str] = mapped_column(String(3))
    operator_code: Mapped[str | None] = mapped_column(String(16))
    area_code_type: Mapped[str] = mapped_column(String(3))
    area_code: Mapped[int | None] = mapped_column(Integer)
    cell_id_kind: Mapped[str] = mapped_column(String(8))
    cell_identity: Mapped[int] = mapped_column(BigInteger)
    site_id: Mapped[int | None] = mapped_column(BigInteger)
    local_cell_id: Mapped[int | None] = mapped_column(BigInteger)
    raw_identifier: Mapped[dict] = mapped_column(JSONB)
    latitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    longitude: Mapped[float | None] = mapped_column(Numeric(9, 6))
    location: Mapped[object | None] = mapped_column(GeographyPoint())
    coordinates_status: Mapped[str] = mapped_column(String(16))
    address: Mapped[str | None] = mapped_column(Text)
    ward: Mapped[str | None] = mapped_column(String(64))
    municipality: Mapped[str | None] = mapped_column(String(128))
    district: Mapped[str | None] = mapped_column(String(64))
    province: Mapped[str | None] = mapped_column(String(64))  # India: state / union territory
    telecom_circle: Mapped[str | None] = mapped_column(String(64))  # migration 0008 (India)
    pincode: Mapped[str | None] = mapped_column(CHAR(6))  # migration 0008 (India)
    area_label: Mapped[str | None] = mapped_column(String(128))
    site_name: Mapped[str | None] = mapped_column(String(128))
    azimuth_deg: Mapped[int | None] = mapped_column(SmallInteger)
    beamwidth_deg: Mapped[int | None] = mapped_column(SmallInteger)
    coverage_basis: Mapped[str | None] = mapped_column(String(32))
    coverage_radius_m: Mapped[int | None] = mapped_column(Integer)
    coverage_source_reference: Mapped[str | None] = mapped_column(String(255))
    coverage_verified_by: Mapped[str | None] = mapped_column(String(64))
    coverage_verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    source_type: Mapped[str] = mapped_column(String(24))
    source_reference: Mapped[str | None] = mapped_column(String(255))
    batch_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    source_row_number: Mapped[int | None] = mapped_column(Integer)
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("cdr_d3.d3_file_object.file_id")
    )
    cell_attribution: Mapped[str] = mapped_column(String(8), server_default="unknown")
    verification_status: Mapped[str] = mapped_column(
        String(16), server_default=VerificationStatus.UNVERIFIED.value
    )
    verified_by: Mapped[str | None] = mapped_column(String(64))
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    verification_note: Mapped[str | None] = mapped_column(Text)
    valid_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    valid_to: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    validity: Mapped[object] = mapped_column(
        TSTZRANGE, Computed("tstzrange(valid_from, valid_to, '[)')", persisted=True)
    )
    change_type: Mapped[str] = mapped_column(String(16))
    supersedes_version_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("logical_key", "valid_from"),
        UniqueConstraint("tower_version_id", "logical_key"),
        # Integrity rules (owner approval 2026-11-08): same logical key for a superseded
        # version; batch_id/source_file_id both NULL or a batch and exactly its file.
        ForeignKeyConstraint(
            ["supersedes_version_id", "logical_key"],
            ["cdr_d3.cell_tower_version.tower_version_id", "cdr_d3.cell_tower_version.logical_key"],
        ),
        ForeignKeyConstraint(
            ["batch_id", "source_file_id"],
            ["cdr_d3.tower_import_batch.batch_id", "cdr_d3.tower_import_batch.file_id"],
            match="FULL",
        ),
        Index("ix_cell_tower_version_location", "location", postgresql_using="gist"),
        Index(
            "ix_cell_tower_version_mcc_mnc_network_generation_cell_identity",
            "mcc",
            "mnc",
            "network_generation",
            "cell_identity",
        ),
        Index("ix_cell_tower_version_operator_code_site_id", "operator_code", "site_id"),
        Index("ix_cell_tower_version_district", "district"),
        Index("ix_cell_tower_version_verification_status", "verification_status"),
        Index("ix_cell_tower_version_batch_id", "batch_id"),
    )


class CellTowerVerificationLog(Base):
    __tablename__ = "cell_tower_verification_log"

    log_id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    tower_version_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("cdr_d3.cell_tower_version.tower_version_id")
    )
    old_status: Mapped[str] = mapped_column(String(16))
    new_status: Mapped[str] = mapped_column(String(16))
    note: Mapped[str | None] = mapped_column(Text)
    actor: Mapped[str] = mapped_column(String(64))
    recorded_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (Index("ix_cell_tower_verification_log_tower_version_id", "tower_version_id"),)
