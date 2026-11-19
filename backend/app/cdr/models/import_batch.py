"""import_batches: one upload action (one or more files) for one case."""

import uuid
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    CheckConstraint, Date, DateTime, Index, Integer, Text, UniqueConstraint, text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, non_negative_check, uuid_pk
from app.cdr.models.enums import ImportBatchStatus, check_in

if TYPE_CHECKING:
    from app.cdr.models.source_file import SourceFile


class ImportBatch(Base):
    __tablename__ = "import_batches"

    # `id` is the system-issued import_id (docs/10-open-decisions.md #23).
    id: Mapped[uuid.UUID] = uuid_pk()
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    status: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=ImportBatchStatus.PENDING.value
    )
    file_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    total_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    accepted_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    rejected_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    duplicate_rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    created_by: Mapped[str | None] = mapped_column(Text)  # user identity pending (#3)
    created_at: Mapped[datetime] = created_at_column()
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    notes: Mapped[str | None] = mapped_column(Text)
    # Import options chosen by the analyst (shown in history). Set at intake:
    operator: Mapped[str | None] = mapped_column(Text)  # declared source operator
    format_override: Mapped[str | None] = mapped_column(Text)  # NULL = by extension
    # Set when processing (last options used):
    source_timezone: Mapped[str | None] = mapped_column(Text)  # IANA name
    date_from: Mapped[date | None] = mapped_column(Date)
    date_to: Mapped[date | None] = mapped_column(Date)
    date_range_mode: Mapped[str | None] = mapped_column(Text)  # flag | exclude

    # Upload order (received_at is set per file as it is received). ORM-only ordering.
    source_files: Mapped[list["SourceFile"]] = relationship(
        back_populates="import_batch", order_by="(SourceFile.received_at, SourceFile.id)"
    )

    __table_args__ = (
        # Target for composite FKs that keep case_id consistent down the hierarchy.
        UniqueConstraint("id", "case_id"),
        check_in("status", ImportBatchStatus),
        non_negative_check(
            "file_count", "total_rows", "accepted_rows", "rejected_rows", "duplicate_rows",
            name="counts_non_negative",
        ),
        CheckConstraint("completed_at >= started_at", name="completed_after_started"),
        CheckConstraint("format_override IN ('csv', 'xls', 'xlsx', 'xml', 'asn1', 'ipdr')", name="format_override"),
        CheckConstraint("date_range_mode IN ('flag', 'exclude')", name="date_range_mode"),
        CheckConstraint("date_from <= date_to", name="date_range_order"),
        Index(None, "operator"),
        Index(None, "case_id", "created_at"),  # B-tree scans backwards for newest-first
        Index(None, "status"),
    )
