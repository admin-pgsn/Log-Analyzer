"""Location findings and analyst notes (migration ``0005_d3_findings``; owner decision P1-B1).

CHECK constraints and triggers live in the migration; this module mirrors columns, keys and
indexes.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKeyConstraint,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.location_base import Base


class LocationFinding(Base):
    __tablename__ = "location_finding"

    finding_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64))
    analysis_type: Mapped[str] = mapped_column(String(32))
    title: Mapped[str] = mapped_column(String(200))
    parameters: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB)
    rule_version: Mapped[str] = mapped_column(String(32))
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    review_status: Mapped[str] = mapped_column(String(16), server_default="pending_review")
    reviewed_by: Mapped[str | None] = mapped_column(String(64))
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    review_note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        UniqueConstraint("finding_id", "case_id"),
        Index("ix_location_finding_case_id_created_at", "case_id", "created_at"),
    )


class AnalystNote(Base):
    __tablename__ = "analyst_note"

    note_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64))
    finding_id: Mapped[uuid.UUID | None] = mapped_column(Uuid)
    text: Mapped[str] = mapped_column(Text)
    created_by: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        ForeignKeyConstraint(
            ["finding_id", "case_id"],
            ["cdr_d3.location_finding.finding_id", "cdr_d3.location_finding.case_id"],
        ),
        Index("ix_analyst_note_case_id_created_at", "case_id", "created_at"),
    )
