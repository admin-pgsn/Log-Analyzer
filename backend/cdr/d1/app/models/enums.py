"""Allowed values for status/type columns.

Stored as `text` with a CHECK constraint (see `check_in`) rather than a PostgreSQL
ENUM, so values can be added in a migration without type rewrites.
"""

from enum import StrEnum

from sqlalchemy import CheckConstraint


class ImportBatchStatus(StrEnum):
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"


class SourceFileStatus(StrEnum):
    RECEIVED = "received"
    PROCESSING = "processing"
    COMPLETED = "completed"
    COMPLETED_WITH_ERRORS = "completed_with_errors"
    FAILED = "failed"
    REJECTED = "rejected"


class FileFormat(StrEnum):
    CSV = "csv"
    XLS = "xls"
    XLSX = "xlsx"
    XML = "xml"
    ASN1 = "asn1"  # schema-driven, needs an ASN.1 profile
    IPDR = "ipdr"  # IPDR/XML documents


class ErrorSeverity(StrEnum):
    ERROR = "error"
    WARNING = "warning"


class DuplicateType(StrEnum):
    FILE = "file"
    RECORD = "record"


class MatchBasis(StrEnum):
    SHA256 = "sha256"
    RECORD_FINGERPRINT = "record_fingerprint"


class DuplicateAction(StrEnum):
    FLAGGED = "flagged"
    SKIPPED = "skipped"


class CustodyEventType(StrEnum):
    RECEIVED = "received"
    HASH_COMPUTED = "hash_computed"
    STORED = "stored"
    PROCESSING_STARTED = "processing_started"
    PROCESSING_COMPLETED = "processing_completed"
    PROCESSING_FAILED = "processing_failed"
    INTEGRITY_VERIFIED = "integrity_verified"
    INTEGRITY_FAILED = "integrity_failed"


class ActorType(StrEnum):
    USER = "user"
    SYSTEM = "system"


def check_in(column: str, values: type[StrEnum], name: str | None = None) -> CheckConstraint:
    """CHECK constraint restricting `column` to the members of `values`."""
    allowed = ", ".join(f"'{member.value}'" for member in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name or column)
