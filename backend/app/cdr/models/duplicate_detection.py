"""duplicate_detections: duplicate-file and duplicate-record findings.

Scope, fingerprint fields and the final list of actions are pending
(docs/10-open-decisions.md #11, #28).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import CheckConstraint, ForeignKey, ForeignKeyConstraint, Index, Integer, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, sha256_check, uuid_pk
from app.cdr.models.enums import DuplicateAction, DuplicateType, MatchBasis, check_in

if TYPE_CHECKING:
    from app.cdr.models.cdr_record import CdrRecord
    from app.cdr.models.source_file import SourceFile


class DuplicateDetection(Base):
    __tablename__ = "duplicate_detections"

    id: Mapped[uuid.UUID] = uuid_pk()
    # The newly imported item.
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    import_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    duplicate_type: Mapped[str] = mapped_column(Text, nullable=False)
    source_row_number: Mapped[int | None] = mapped_column(Integer)
    cdr_record_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cdr_records.id", ondelete="RESTRICT")
    )
    # What it matched.
    matched_source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("source_files.id", ondelete="RESTRICT")
    )
    matched_cdr_record_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("cdr_records.id", ondelete="RESTRICT")
    )
    match_basis: Mapped[str] = mapped_column(Text, nullable=False)
    match_value: Mapped[str] = mapped_column(Text, nullable=False)
    action_taken: Mapped[str] = mapped_column(Text, nullable=False)
    detected_at: Mapped[datetime] = created_at_column()

    source_file: Mapped["SourceFile"] = relationship(
        foreign_keys=[source_file_id, import_id, case_id]
    )
    matched_source_file: Mapped["SourceFile | None"] = relationship(
        foreign_keys=[matched_source_file_id]
    )
    cdr_record: Mapped["CdrRecord | None"] = relationship(foreign_keys=[cdr_record_id])
    matched_cdr_record: Mapped["CdrRecord | None"] = relationship(
        foreign_keys=[matched_cdr_record_id]
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_file_id", "import_id", "case_id"],
            ["source_files.id", "source_files.import_id", "source_files.case_id"],
            ondelete="RESTRICT",
        ),
        check_in("duplicate_type", DuplicateType),
        check_in("match_basis", MatchBasis),
        check_in("action_taken", DuplicateAction),
        sha256_check("match_value"),
        CheckConstraint("source_row_number >= 1", name="source_row_number_positive"),
        CheckConstraint(
            "duplicate_type <> 'file' OR (match_basis = 'sha256'"
            " AND matched_source_file_id IS NOT NULL AND source_row_number IS NULL"
            " AND cdr_record_id IS NULL AND matched_cdr_record_id IS NULL)",
            name="file_duplicate_shape",
        ),
        CheckConstraint(
            "duplicate_type <> 'record' OR (match_basis = 'record_fingerprint'"
            " AND source_row_number IS NOT NULL AND matched_cdr_record_id IS NOT NULL)",
            name="record_duplicate_shape",
        ),
        Index(None, "import_id"),
        Index(None, "source_file_id"),
        Index(None, "matched_source_file_id"),
        Index(None, "matched_cdr_record_id"),
    )
