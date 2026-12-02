"""Finalised investigation summaries (migration ``0006_d3_summary_final``; owner decision O4).

CHECK constraints and triggers live in the migration; this module mirrors columns, keys and
indexes.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CHAR, DateTime, Index, Integer, String, UniqueConstraint, Uuid, func
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.location_base import Base


class SummaryFinal(Base):
    __tablename__ = "summary_final"

    final_id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True)
    case_id: Mapped[str] = mapped_column(String(64))
    version: Mapped[int] = mapped_column(Integer)
    period_from: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    period_to: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    parameters: Mapped[dict] = mapped_column(JSONB)
    snapshot: Mapped[dict] = mapped_column(JSONB)
    snapshot_sha256: Mapped[str] = mapped_column(CHAR(64))
    rule_version: Mapped[str] = mapped_column(String(32))
    finalized_by: Mapped[str] = mapped_column(String(64))
    finalized_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )

    __table_args__ = (
        UniqueConstraint("case_id", "version"),
        Index("ix_summary_final_case_id_finalized_at", "case_id", "finalized_at"),
    )
