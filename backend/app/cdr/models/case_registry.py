"""case_registry / case_access: cases created by analysts in the import UI (provisional, #22).

Ownership of a shared `cases` table is still open (#22: Team / Developer 2–3), so Developer 1 keeps
its own registry under a non-colliding name. Only the agreed field exists: `case_id`, with the #37
format rules (non-empty, no surrounding spaces, ≤ 200 characters, no control characters).

Access: the identity provider's token remains the primary source (`case_ids` claim, all-cases
role). `case_access` adds database grants; the creator of a case is granted access to it. Case IDs
are unique ignoring letter case, so "CASE-1" and "case-1" cannot both exist.
"""

from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column


class CaseRegistry(Base):
    __tablename__ = "case_registry"

    case_id: Mapped[str] = mapped_column(CaseIdType, primary_key=True)
    created_by: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = created_at_column()

    __table_args__ = (
        CheckConstraint("case_id = btrim(case_id) AND length(case_id) BETWEEN 1 AND 200", name="format"),
        Index("uq_case_registry_case_id_lower", text("lower(case_id)"), unique=True),
    )


class CaseAccess(Base):
    __tablename__ = "case_access"

    case_id: Mapped[str] = mapped_column(
        CaseIdType, ForeignKey("case_registry.case_id", ondelete="RESTRICT"), primary_key=True)
    subject: Mapped[str] = mapped_column(Text, primary_key=True)
    granted_by: Mapped[str] = mapped_column(Text, nullable=False)
    granted_at: Mapped[datetime] = created_at_column()

    __table_args__ = (Index("ix_case_access_subject", "subject"),)
