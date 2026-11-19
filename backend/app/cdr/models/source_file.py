"""source_files: one original uploaded file — the evidence record.

Evidence columns (filename, format, size, SHA-256, storage key, receipt details and
provenance) are immutable after insert and rows cannot be deleted; this is enforced
by database triggers created in the initial migration.
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, WriteOnlyMapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import (
    CaseIdType,
    created_at_column,
    non_negative_check,
    sha256_check,
    uuid_pk,
)
from app.cdr.models.enums import FileFormat, SourceFileStatus, check_in

if TYPE_CHECKING:
    from app.cdr.models.cdr_record import CdrRecord
    from app.cdr.models.custody_event import CustodyEvent
    from app.cdr.models.import_batch import ImportBatch
    from app.cdr.models.validation_error import ImportValidationError

# Columns the database refuses to change after insert (see migration triggers).
IMMUTABLE_COLUMNS = (
    "import_id",
    "case_id",
    "original_filename",
    "file_format",
    "size_bytes",
    "sha256",
    "storage_key",
    "received_at",
    "received_by",
)


class SourceFile(Base):
    __tablename__ = "source_files"

    id: Mapped[uuid.UUID] = uuid_pk()
    import_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    original_filename: Mapped[str] = mapped_column(Text, nullable=False)
    file_format: Mapped[str] = mapped_column(Text, nullable=False)
    declared_media_type: Mapped[str | None] = mapped_column(Text)
    detected_media_type: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    sha256: Mapped[str] = mapped_column(Text, nullable=False)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False, unique=True)
    received_at: Mapped[datetime] = created_at_column()
    received_by: Mapped[str | None] = mapped_column(Text)  # user identity pending (#3)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=SourceFileStatus.RECEIVED.value
    )
    # Encoding, delimiter, sheet, header row, field mapping and timezone actually used.
    parse_options: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    source_timezone: Mapped[str | None] = mapped_column(Text)  # IANA name (#26)
    # Operator of this file (per-file value from a multi-operator upload, else the import's).
    declared_operator: Mapped[str | None] = mapped_column(Text)
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    accepted_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    rejected_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    duplicate_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    duplicate_of_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="RESTRICT")
    )
    error_code: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    processing_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    processing_completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    import_batch: Mapped["ImportBatch"] = relationship(back_populates="source_files")
    duplicate_of: Mapped["SourceFile | None"] = relationship(
        remote_side=[id], foreign_keys=[duplicate_of_file_id]
    )
    # Potentially millions of rows: write-only collections never load implicitly.
    cdr_records: WriteOnlyMapped["CdrRecord"] = relationship(back_populates="evidence_file")
    validation_errors: WriteOnlyMapped["ImportValidationError"] = relationship(
        back_populates="source_file"
    )
    custody_events: Mapped[list["CustodyEvent"]] = relationship(
        back_populates="source_file", order_by="CustodyEvent.sequence_number"
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["import_id", "case_id"],
            ["import_batches.id", "import_batches.case_id"],
            ondelete="RESTRICT",
        ),
        # Targets for child composite FKs.
        UniqueConstraint("id", "import_id", "case_id"),
        UniqueConstraint("id", "case_id"),
        check_in("file_format", FileFormat),
        check_in("status", SourceFileStatus),
        sha256_check("sha256"),
        CheckConstraint("size_bytes > 0", name="size_bytes_positive"),
        non_negative_check(
            "total_rows", "accepted_rows", "rejected_rows", "duplicate_rows",
            name="counts_non_negative",
        ),
        CheckConstraint(
            "processing_completed_at >= processing_started_at",
            name="processing_completed_after_started",
        ),
        CheckConstraint("duplicate_of_file_id <> id", name="not_duplicate_of_self"),
        Index(None, "sha256"),
        Index(None, "case_id", "sha256"),
        Index(None, "import_id"),
    )
