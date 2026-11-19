"""Column helpers shared by the models."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, Text, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

# Provisional type for `case_id` (docs/10-open-decisions.md #22). The sample data uses
# text values such as "CASE001" and no `cases` table exists yet, so there is no FK.
# Change it here (plus a migration) once the owner of `cases` defines the key type.
CaseIdType = Text

SHA256_PATTERN = "^[0-9a-f]{64}$"


def uuid_pk() -> Mapped[uuid.UUID]:
    return mapped_column(
        UUID(as_uuid=True), primary_key=True, server_default=text("gen_random_uuid()")
    )


def created_at_column() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


def sha256_check(column: str, name: str | None = None) -> CheckConstraint:
    """Lowercase hex SHA-256. NULL passes, so nullable hash columns stay optional."""
    return CheckConstraint(f"{column} ~ '{SHA256_PATTERN}'", name=name or f"{column}_format")


def non_negative_check(*columns: str, name: str) -> CheckConstraint:
    return CheckConstraint(" AND ".join(f"{c} >= 0" for c in columns), name=name)
