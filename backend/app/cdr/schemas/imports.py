"""Response schemas for upload/evidence endpoints.

Internal storage details (storage key/path) are deliberately not exposed in file
metadata. Field names here are Developer 1's API and are provisional until the shared
API conventions are agreed (docs/10-open-decisions.md #2).
"""

import uuid
from datetime import date, datetime, timedelta
from typing import Any, Generic, Literal, TypeVar

from pydantic import BaseModel, ConfigDict, Field, computed_field

T = TypeVar("T")


class SourceFileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source_file_id: uuid.UUID = Field(validation_alias="id")
    import_id: uuid.UUID
    case_id: str
    original_filename: str
    file_format: str
    declared_media_type: str | None
    detected_media_type: str | None
    size_bytes: int
    sha256: str
    status: str
    received_at: datetime
    received_by: str | None
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    duplicate_rows: int
    duplicate_of_file_id: uuid.UUID | None
    error_code: str | None
    error_message: str | None
    processing_started_at: datetime | None
    processing_completed_at: datetime | None
    parse_options: dict[str, Any] | None
    declared_operator: str | None = None


class ImportSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    import_id: uuid.UUID = Field(validation_alias="id")
    case_id: str
    status: str
    file_count: int
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    duplicate_rows: int
    created_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    created_by: str | None = None
    operator: str | None = None
    format_override: str | None = None
    source_timezone: str | None = None
    date_from: date | None = None
    date_to: date | None = None
    date_range_mode: str | None = None


class SkippedFileResponse(BaseModel):
    source_file_id: uuid.UUID
    code: str
    message: str


class ImportBatchResponse(ImportSummaryResponse):
    files: list[SourceFileResponse] = Field(validation_alias="source_files")
    # Files a processing call could not take (e.g. FILE_BUSY, CASE_BUSY). Empty otherwise.
    skipped: list[SkippedFileResponse] = Field(default_factory=list)
    # "queued" / "running" while a background job of this import is waiting or in progress; null otherwise. Screens keep polling while set.
    background_job: str | None = None


class Page(BaseModel, Generic[T]):
    items: list[T]
    total: int
    limit: int
    offset: int


class ProcessRequest(BaseModel):
    """Options for (re)processing. Applies to every file processed by the call."""

    model_config = ConfigDict(extra="forbid")

    field_mapping: dict[str, str | None] | None = Field(
        default=None,
        description=("{target_field: source column | null}. null = explicitly unmapped (never "
                     "filled by name fallback). Unspecified contract fields map by identical "
                     "name. Targets: the 15 contract fields plus call_direction, service_type."),
    )
    csv_delimiter: str = Field(default=",", min_length=1, max_length=1)
    encoding: str | None = Field(default=None, description="Text encoding; default UTF-8/BOM")
    sheet_name: str | None = Field(default=None, description="Excel worksheet; default first")
    asn1_profile: str | None = Field(default=None, description="ASN.1 profile name (ASN1_PROFILE_DIR)")
    header_row: int = Field(default=1, ge=1, le=1000,
                            description="CSV/Excel: 1-based row with the column names; rows above are skipped")
    source_timezone: str | None = Field(
        default=None,
        description=("IANA zone for timestamps without an offset, e.g. Asia/Kolkata. Applied "
                     "only when source_timezone_confirmed is true; there is no server default."))
    source_timezone_confirmed: bool = Field(
        default=False,
        description=("The analyst confirmed source_timezone for timestamps without an offset. "
                     "Processing fails (SOURCE_TIMEZONE_REQUIRED) when such a timestamp has no "
                     "confirmed zone. Recorded in parse_options and custody."))
    date_from: date | None = Field(default=None, description="Inclusive start date")
    date_to: date | None = Field(default=None, description="Inclusive end date")
    date_order: Literal["DMY", "MDY"] | None = Field(
        default=None, description="Order of D/M/Y-style timestamps (DMY = DD/MM/YYYY). Unset: only unambiguous dates are accepted.")
    date_range_mode: Literal["flag", "exclude"] = Field(
        default="flag",
        description=("flag: keep out-of-range records with a warning; exclude: reject "
                     "out-of-range rows (logged as TIMESTAMP_OUT_OF_RANGE). Compared with the "
                     "date of the timestamp as written in the source."))


class ValidationIssueResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    source_file_id: uuid.UUID
    source_row_number: int | None
    cdr_record_id: uuid.UUID | None
    field_name: str | None
    source_column: str | None
    source_value: str | None
    error_code: str
    severity: str
    message: str
    created_at: datetime


class DuplicateResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    duplicate_type: str
    source_file_id: uuid.UUID
    source_row_number: int | None
    cdr_record_id: uuid.UUID | None
    matched_source_file_id: uuid.UUID | None
    matched_cdr_record_id: uuid.UUID | None
    match_basis: str
    match_value: str
    action_taken: str
    detected_at: datetime


class CdrRecordResponse(BaseModel):
    """Normalized record with provenance and the original source values."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    case_id: str
    import_id: uuid.UUID
    source_file_id: uuid.UUID
    source_row_number: int
    record_id: str | None
    a_party: str | None
    b_party: str | None
    timestamp: datetime | None
    duration_seconds: int | None
    call_type: str | None
    imei: str | None
    imsi: str | None
    tower_id: str | None
    lac: str | None
    operator: str | None
    network_type: str | None
    source_file: str | None
    timestamp_utc: datetime | None = None
    timestamp_utc_offset_minutes: int | None = None
    timestamp_tz_source: str | None = None
    timestamp_timezone: str | None = None  # confirmed IANA zone used (OPEN-06)
    a_party_canonical: str | None = None  # np-msisdn.v1 (OPEN-02); a_party stays as given
    b_party_canonical: str | None = None
    msisdn_rule_version: str | None = None
    call_direction: str | None = None
    service_type: str | None = None
    date_range_status: str | None = None
    network_generation: str | None = None
    record_fingerprint: str
    source_values: dict[str, Any]
    created_at: datetime

    @computed_field  # type: ignore[prop-decorator]
    @property
    def end_timestamp_utc(self) -> datetime | None:
        """Derived, not stored: call end = timestamp_utc + duration_seconds. Only when both
        are known; never computed from the local wall clock (wrong across DST changes)."""
        if self.timestamp_utc is None or self.duration_seconds is None:
            return None
        return self.timestamp_utc + timedelta(seconds=self.duration_seconds)


class CustodyEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    sequence_number: int
    event_type: str
    occurred_at: datetime
    actor_type: str
    actor_id: str | None
    sha256_observed: str | None
    details: dict[str, Any] | None
    previous_event_hash: str | None
    event_hash: str


class CustodyLogResponse(BaseModel):
    source_file_id: uuid.UUID
    chain_valid: bool
    events: list[CustodyEventResponse]


class IntegrityCheckResponse(BaseModel):
    source_file_id: uuid.UUID
    intact: bool
    expected_sha256: str
    observed_sha256: str | None
    verified_at: datetime
    custody_sequence_number: int


class SourceReference(BaseModel):
    """Where a record came from: the preserved evidence file and the row in it."""
    source_file_id: uuid.UUID
    import_id: uuid.UUID
    original_filename: str
    file_format: str
    sha256: str
    source_row_number: int
    row_number_definition: str | None


class RecordDetailResponse(BaseModel):
    record: CdrRecordResponse
    source_reference: SourceReference
    issues: list[ValidationIssueResponse]


class PreviewIssue(BaseModel):
    code: str
    severity: str
    message: str
    field_name: str | None
    source_column: str | None
    source_value: str | None


class PreviewRow(BaseModel):
    row_number: int
    status: Literal["accepted", "rejected"]
    source_values: dict[str, str | None]
    normalized: dict[str, Any] | None
    issues: list[PreviewIssue]


class PreviewResponse(BaseModel):
    file_name: str
    file_format: str
    detected_media_type: str
    size_bytes: int
    sha256: str
    columns: list[str]
    suggested_mapping: dict[str, str | None]
    effective_mapping: dict[str, str | None]
    rows: list[PreviewRow]
    rows_checked: int
    accepted: int
    rejected: int
    warnings: int
    blank_rows_skipped: int
    truncated: bool
    parse_error: dict[str, Any] | None
    options: dict[str, Any]
    auto_mapped: dict[str, str] = {}  # targets filled by the shared auto-mapping rules
    ambiguous_mappings: dict[str, list[str]] = {}  # target → candidate columns, none chosen
    mapping_checks: list[dict[str, Any]] = []  # field-level value checks (level error|warning)
    timezone_summary: dict[str, Any] = {}  # how sampled timestamps get UTC (never guessed)
