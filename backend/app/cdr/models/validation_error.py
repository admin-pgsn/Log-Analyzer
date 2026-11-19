"""validation_errors: one row- or field-level finding produced during import.

A row with any `error` is rejected. `warning` findings may belong to accepted rows,
in which case `cdr_record_id` is set (acceptance policy: docs/10-open-decisions.md #10).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, Integer, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, uuid_pk
from app.cdr.models.enums import ErrorSeverity, check_in

if TYPE_CHECKING:
    from app.cdr.models.cdr_record import CdrRecord
    from app.cdr.models.source_file import SourceFile


class ImportValidationError(Base):
    __tablename__ = "validation_errors"

    id: Mapped[uuid.UUID] = uuid_pk()
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    import_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_row_number: Mapped[int | None] = mapped_column(Integer)  # NULL = file/header level
    cdr_record_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cdr_records.id", ondelete="RESTRICT")
    )
    field_name: Mapped[str | None] = mapped_column(Text)  # contract field affected
    source_column: Mapped[str | None] = mapped_column(Text)  # original column/element name
    source_value: Mapped[str | None] = mapped_column(Text)  # original value exactly as read
    error_code: Mapped[str] = mapped_column(Text, nullable=False)
    severity: Mapped[str] = mapped_column(Text, nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()

    source_file: Mapped["SourceFile"] = relationship(
        back_populates="validation_errors", foreign_keys=[source_file_id, import_id, case_id]
    )
    cdr_record: Mapped["CdrRecord | None"] = relationship(foreign_keys=[cdr_record_id])

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_file_id", "import_id", "case_id"],
            ["source_files.id", "source_files.import_id", "source_files.case_id"],
            ondelete="RESTRICT",
        ),
        check_in("severity", ErrorSeverity),
        CheckConstraint("source_row_number >= 1", name="source_row_number_positive"),
        CheckConstraint(
            "cdr_record_id IS NULL OR severity = 'warning'",
            name="accepted_record_only_warnings",
        ),
        Index(None, "source_file_id", "source_row_number"),
        Index(None, "import_id", "error_code"),
        Index(None, "cdr_record_id"),
    )
