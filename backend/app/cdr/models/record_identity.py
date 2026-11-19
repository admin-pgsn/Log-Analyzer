"""record_identities: one row per logical CDR record in a case (database-level duplicate guard).

The primary key (case_id, record_fingerprint) is the authority on "has this call already been
stored in this case?". Processing claims a fingerprint with INSERT ... ON CONFLICT DO NOTHING
before storing the record, so two concurrent transactions can never both store the same
logical record: the second one blocks on the key until the first commits, then sees the
conflict and counts the row as a duplicate. `cdr_record_id` is the first stored occurrence.

The foreign key is DEFERRABLE INITIALLY DEFERRED because the identity is claimed before the
record row is inserted in the same transaction; processing sets it IMMEDIATE right after the
insert so the reference is checked within the chunk. Fingerprint fields and scope: #28.
"""

import uuid
from datetime import datetime

from sqlalchemy import ForeignKeyConstraint, PrimaryKeyConstraint, Text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, sha256_check


class RecordIdentity(Base):
    __tablename__ = "record_identities"

    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)
    record_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)
    cdr_record_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False, unique=True)
    import_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    created_at: Mapped[datetime] = created_at_column()

    __table_args__ = (
        PrimaryKeyConstraint("case_id", "record_fingerprint"),
        ForeignKeyConstraint(["cdr_record_id"], ["cdr_records.id"], ondelete="RESTRICT",
                             deferrable=True, initially="DEFERRED"),
        sha256_check("record_fingerprint"),
    )
