"""cdr_records: one accepted, normalized CDR row.

The 15 contract fields use the exact names from the team-supplied sample header
(`sample-data/csv/sample_cdr.csv`). They are all nullable: which fields are required
is part of the pending shared data contract (docs/10-open-decisions.md #1, #27).

`case_id`, `import_id` and `source_file` are contract fields that the system fills
from the import batch and evidence record; any values found inside the file are
preserved unchanged in `source_values` (#22, #23, #25).
"""

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.cdr.db.base import Base
from app.cdr.models.common import CaseIdType, created_at_column, sha256_check, uuid_pk

if TYPE_CHECKING:
    from app.cdr.models.source_file import SourceFile

# Contract field names, in sample-header order. Used by tests to guard against drift.
CONTRACT_FIELDS = (
    "record_id",
    "case_id",
    "import_id",
    "a_party",
    "b_party",
    "timestamp",
    "duration_seconds",
    "call_type",
    "imei",
    "imsi",
    "tower_id",
    "lac",
    "operator",
    "network_type",
    "source_file",
)


class CdrRecord(Base):
    __tablename__ = "cdr_records"

    # --- Provenance and system columns ---
    id: Mapped[uuid.UUID] = uuid_pk()
    source_file_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    source_row_number: Mapped[int] = mapped_column(Integer, nullable=False)  # #30
    # Original values exactly as read, keyed by original column/element name (#29).
    source_values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    record_fingerprint: Mapped[str] = mapped_column(Text, nullable=False)  # fields: #28
    created_at: Mapped[datetime] = created_at_column()

    # --- Contract fields (sample header names, verbatim) ---
    record_id: Mapped[str | None] = mapped_column(Text)  # meaning/scope: #24
    case_id: Mapped[str] = mapped_column(CaseIdType, nullable=False)  # system-assigned
    import_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    a_party: Mapped[str | None] = mapped_column(Text)
    b_party: Mapped[str | None] = mapped_column(Text)
    # Stored as given by the source, WITHOUT a time zone: assigning one would be an
    # assumption until the source-timezone rule is agreed (#26).
    timestamp: Mapped[datetime | None] = mapped_column(DateTime(timezone=False))
    duration_seconds: Mapped[int | None] = mapped_column(Integer)
    call_type: Mapped[str | None] = mapped_column(Text)
    imei: Mapped[str | None] = mapped_column(Text)
    imsi: Mapped[str | None] = mapped_column(Text)
    tower_id: Mapped[str | None] = mapped_column(Text)
    lac: Mapped[str | None] = mapped_column(Text)
    operator: Mapped[str | None] = mapped_column(Text)
    network_type: Mapped[str | None] = mapped_column(Text)
    source_file: Mapped[str | None] = mapped_column(Text)  # original filename (#25)

    # --- Derived normalization (Developer 1; raw values stay in source_values) ---
    # UTC instant when a zone is known (offset in the value, or the import timezone).
    timestamp_utc: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    timestamp_utc_offset_minutes: Mapped[int | None] = mapped_column(Integer)
    timestamp_tz_source: Mapped[str | None] = mapped_column(Text)  # source_offset | import_timezone
    # Confirmed IANA zone used for this value when tz source is import_timezone (OPEN-06).
    timestamp_timezone: Mapped[str | None] = mapped_column(Text)
    # Canonical MSISDN (OPEN-02), else NULL. Rule np-msisdn.v1 (legacy Nepal): 977 + 10-digit
    # mobile. Rule in-msisdn.v1 (India): 91 + 10-digit mobile starting 6-9.
    # The original a_party / b_party values above are never changed.
    a_party_canonical: Mapped[str | None] = mapped_column(Text)
    b_party_canonical: Mapped[str | None] = mapped_column(Text)
    msisdn_rule_version: Mapped[str | None] = mapped_column(Text)  # np-msisdn.v1 | in-msisdn.v1
    # Explicit tokens only; never inferred (see normalization_service).
    call_direction: Mapped[str | None] = mapped_column(Text)  # incoming | outgoing
    service_type: Mapped[str | None] = mapped_column(Text)  # voice | sms | data
    date_range_status: Mapped[str | None] = mapped_column(Text)  # in_range | out_of_range | not_evaluated
    network_generation: Mapped[str | None] = mapped_column(Text)  # 2G | 3G | 4G | 5G (from network_type)

    # Named `evidence_file` because `source_file` is a contract field (filename text).
    evidence_file: Mapped["SourceFile"] = relationship(
        back_populates="cdr_records", foreign_keys=[source_file_id, import_id, case_id]
    )

    __table_args__ = (
        ForeignKeyConstraint(
            ["source_file_id", "import_id", "case_id"],
            ["source_files.id", "source_files.import_id", "source_files.case_id"],
            ondelete="RESTRICT",
        ),
        UniqueConstraint("source_file_id", "source_row_number"),
        CheckConstraint("source_row_number >= 1", name="source_row_number_positive"),
        CheckConstraint("duration_seconds >= 0", name="duration_seconds_non_negative"),
        CheckConstraint(
            "jsonb_typeof(source_values) = 'object'", name="source_values_is_object"
        ),
        sha256_check("record_fingerprint"),
        CheckConstraint("timestamp_tz_source IN ('source_offset', 'import_timezone')",
                        name="timestamp_tz_source"),
        CheckConstraint("(timestamp_utc IS NULL) = (timestamp_tz_source IS NULL)",
                        name="timestamp_utc_has_source"),
        CheckConstraint("(timestamp_timezone IS NOT NULL) = "
                        "(timestamp_tz_source IS NOT DISTINCT FROM 'import_timezone')",
                        name="timestamp_timezone_matches_source"),
        # Supported-rule registry (migration f3b8a1c6d7e2): a canonical value is only valid
        # under its own row's rule version. np-msisdn.v1 is legacy (Nepal); in-msisdn.v1 is India.
        CheckConstraint(
            "a_party_canonical IS NULL "
            "OR (msisdn_rule_version = 'np-msisdn.v1' AND a_party_canonical ~ '^9779[0-9]{9}$') "
            "OR (msisdn_rule_version = 'in-msisdn.v1' AND a_party_canonical ~ '^91[6-9][0-9]{9}$')",
            name="a_party_canonical"),
        CheckConstraint(
            "b_party_canonical IS NULL "
            "OR (msisdn_rule_version = 'np-msisdn.v1' AND b_party_canonical ~ '^9779[0-9]{9}$') "
            "OR (msisdn_rule_version = 'in-msisdn.v1' AND b_party_canonical ~ '^91[6-9][0-9]{9}$')",
            name="b_party_canonical"),
        CheckConstraint("msisdn_rule_version IN ('np-msisdn.v1', 'in-msisdn.v1')",
                        name="msisdn_rule_version"),
        CheckConstraint("(a_party_canonical IS NULL AND b_party_canonical IS NULL) "
                        "OR msisdn_rule_version IS NOT NULL", name="msisdn_canonical_has_rule"),
        CheckConstraint("call_direction IN ('incoming', 'outgoing')", name="call_direction"),
        CheckConstraint("service_type IN ('voice', 'sms', 'data')", name="service_type"),
        CheckConstraint("network_generation IN ('2G', '3G', '4G', '5G')", name="network_generation"),
        CheckConstraint("date_range_status IN ('in_range', 'out_of_range', 'not_evaluated')",
                        name="date_range_status"),
        Index(None, "case_id", "timestamp"),
        Index(None, "case_id", "a_party"),
        Index(None, "case_id", "b_party"),
        Index(None, "case_id", "a_party_canonical"),
        Index(None, "case_id", "b_party_canonical"),
        Index(None, "case_id", "imei"),
        Index(None, "case_id", "imsi"),
        Index(None, "case_id", "tower_id"),
        Index(None, "case_id", "record_fingerprint"),
        Index(None, "import_id"),
        Index(None, "case_id", "timestamp_utc"),
    )
