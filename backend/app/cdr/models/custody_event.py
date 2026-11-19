"""custody_events: append-only chain of custody for each source file.

UPDATE, DELETE and TRUNCATE are rejected by database triggers (initial migration).
`event_hash` chains each event to the previous one; computing it is the custody
service's job (hash-chain design: docs/10-open-decisions.md #31).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import CheckConstraint, ForeignKeyConstraint, Index, Integer, Text, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, sha256_check, uuid_pk
from app.cdr.models.enums import ActorType, CustodyEventType, check_in

if TYPE_CHECKING:
    from app.cdr.models.import_batch import ImportBatch
    from app.cdr.models.source_file import SourceFile


class CustodyEvent(Base):
    __tablename__ = "custody_events"

    id: Mapped[uuid.UUID] = uuid_pk()
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    import_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    sequence_number: Mapped[int] = mapped_column(Integer, nullable=False)
    event_type: Mapped[str] = mapped_column(Text, nullable=False)
    occurred_at: Mapped[datetime] = created_at_column()
    actor_type: Mapped[str] = mapped_column(Text, nullable=False)
    actor_id: Mapped[str | None] = mapped_column(Text)  # user identity pending (#3)
    sha256_observed: Mapped[str | None] = mapped_column(Text)
    details: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    previous_event_hash: Mapped[str | None] = mapped_column(Text)
    event_hash: Mapped[str] = mapped_column(Text, nullable=False)

    source_file: Mapped["SourceFile"] = relationship(
        back_populates="custody_events", foreign_keys=[source_file_id, case_id]
    )
    # Read-only: shares case_id with `source_file`, which owns writes to that column.
    import_batch: Mapped["ImportBatch | None"] = relationship(
        foreign_keys=[import_id, case_id], viewonly=True
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_file_id", "case_id"],
            ["source_files.id", "source_files.case_id"],
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["import_id", "case_id"],
            ["import_batches.id", "import_batches.case_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("source_file_id", "sequence_number"),
        check_in("event_type", CustodyEventType),
        check_in("actor_type", ActorType),
        CheckConstraint("sequence_number >= 1", name="sequence_number_positive"),
        CheckConstraint(
            "(sequence_number = 1) = (previous_event_hash IS NULL)",
            name="previous_hash_iff_not_first",
        ),
        sha256_check("sha256_observed"),
        sha256_check("previous_event_hash"),
        sha256_check("event_hash"),
        Index(None, "case_id", "occurred_at"),
    )
