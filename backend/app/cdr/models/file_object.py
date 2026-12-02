"""``cdr_d3.d3_file_object`` - every file Developer 3 stores (tower source files, reports).

Lifecycle (enforced by a database trigger, see migration 0001):
    staging -> quarantined -> final | rejected_content | rejected_malware | failed
    staging -> final | rejected_content | failed        (internally generated files)
Terminal rows can never be changed or deleted. Hash/size/location columns are write-once.
``content_sha256`` is the SHA-256 of the plaintext downloadable bytes (plan v2.1 section 2).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CHAR,
    BigInteger,
    CheckConstraint,
    DateTime,
    Index,
    String,
    Text,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.location_base import Base


class FilePurpose(StrEnum):
    TOWER_SOURCE = "tower_source"
    REPORT = "report"


class FileStatus(StrEnum):
    STAGING = "staging"
    QUARANTINED = "quarantined"
    FINAL = "final"
    REJECTED_CONTENT = "rejected_content"
    REJECTED_MALWARE = "rejected_malware"
    FAILED = "failed"


class ScanStatus(StrEnum):
    NOT_REQUIRED = "not_required"
    PENDING = "pending"
    CLEAN = "clean"
    DETECTED = "detected"
    ERROR = "error"
    UNAVAILABLE = "unavailable"  # Step 5
    TIMEOUT = "timeout"  # Step 5
    INCONCLUSIVE = "inconclusive"  # Step 5


class ReviewStatus(StrEnum):
    """Manual review of a quarantined upload (Step 5). No automatic release exists."""

    PENDING = "pending"
    RELEASE_APPROVED = "release_approved"
    RELEASED = "released"
    REJECTED = "rejected"


TERMINAL_FILE_STATUSES = frozenset(
    {FileStatus.FINAL, FileStatus.REJECTED_CONTENT, FileStatus.REJECTED_MALWARE, FileStatus.FAILED}
)

# Purposes whose files come from users and therefore must pass quarantine + manual release.
QUARANTINE_REQUIRED_PURPOSES = frozenset({FilePurpose.TOWER_SOURCE.value})


def _in(column: str, values: type[StrEnum]) -> str:
    return f"{column} IN ({', '.join(repr(v.value) for v in values)})"


class FileObject(Base):
    __tablename__ = "d3_file_object"

    file_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    purpose: Mapped[str] = mapped_column(String(32))
    status: Mapped[str] = mapped_column(String(24), server_default=FileStatus.STAGING.value)
    case_id: Mapped[str | None] = mapped_column(String(64))
    original_file_name: Mapped[str | None] = mapped_column(String(255))
    declared_media_type: Mapped[str | None] = mapped_column(String(100))
    detected_media_type: Mapped[str | None] = mapped_column(String(100))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    content_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    ciphertext_sha256: Mapped[str | None] = mapped_column(CHAR(64))
    storage_path: Mapped[str | None] = mapped_column(Text)
    key_version: Mapped[str | None] = mapped_column(String(64))
    encryption_format: Mapped[str | None] = mapped_column(String(16))
    scan_status: Mapped[str | None] = mapped_column(String(24))
    scan_details: Mapped[dict | None] = mapped_column(JSONB)
    rejection_reason: Mapped[str | None] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    status_changed_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finalized_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Step 5 (migration 0002): quarantine and manual review
    quarantine_reason: Mapped[str | None] = mapped_column(String(64))
    validation_report: Mapped[dict | None] = mapped_column(JSONB)
    review_status: Mapped[str | None] = mapped_column(String(24))
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(_in("purpose", FilePurpose), name="purpose_valid"),
        CheckConstraint(_in("status", FileStatus), name="status_valid"),
        CheckConstraint(
            "review_status IS NULL OR " + _in("review_status", ReviewStatus),
            name="review_status_valid",
        ),
        CheckConstraint(
            "scan_status IS NULL OR " + _in("scan_status", ScanStatus), name="scan_status_valid"
        ),
        CheckConstraint(
            "content_sha256 IS NULL OR content_sha256 ~ '^[0-9a-f]{64}$'",
            name="content_sha256_hex",
        ),
        CheckConstraint(
            "ciphertext_sha256 IS NULL OR ciphertext_sha256 ~ '^[0-9a-f]{64}$'",
            name="ciphertext_sha256_hex",
        ),
        CheckConstraint("size_bytes IS NULL OR size_bytes >= 0", name="size_non_negative"),
        CheckConstraint(
            "status <> 'final' OR (content_sha256 IS NOT NULL AND ciphertext_sha256 IS NOT NULL"
            " AND size_bytes IS NOT NULL AND storage_path IS NOT NULL"
            " AND key_version IS NOT NULL AND encryption_format IS NOT NULL"
            " AND finalized_at IS NOT NULL)",
            name="final_is_complete",
        ),
        Index("ix_d3_file_object_purpose_status", "purpose", "status"),
        Index("ix_d3_file_object_content_sha256", "content_sha256"),
        Index("ix_d3_file_object_status_created_at", "status", "created_at"),
    )
