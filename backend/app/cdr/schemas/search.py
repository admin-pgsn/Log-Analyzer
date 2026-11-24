from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field


class CdrRecord(BaseModel):
    record_id: str
    case_id: str
    import_id: str
    a_party: str = Field(description="Original value as recorded (display value; never rewritten)")
    b_party: str = Field(description="Original value as recorded (display value; never rewritten)")
    a_party_canonical: str | None = Field(
        None, description="Canonical number under this row's msisdn_rule_version (digits: 91... for "
        "in-msisdn.v1, 977... for np-msisdn.v1); null when not canonical")
    b_party_canonical: str | None = Field(
        None, description="Canonical number under this row's msisdn_rule_version (digits: 91... for "
        "in-msisdn.v1, 977... for np-msisdn.v1); null when not canonical")
    msisdn_rule_version: str | None = Field(
        None, description="Rule of this row (np-msisdn.v1 legacy Nepal, in-msisdn.v1 India), from "
        "Developer 1; null when no number was evaluated. Rows of one result may differ.")
    start_timestamp: datetime
    end_timestamp: datetime | None = Field(
        None, description="Call end: start + duration, derived by the data view from the start time in UTC. Null when the start "
        "in UTC is unknown (source time zone not confirmed at import) or there is no duration."
    )
    duration_seconds: int | None = None
    call_type: str | None = None
    direction: str = Field(description="OUT / IN relative to a_party, or UNKNOWN")
    comm_category: str = Field(description="CALL / SMS / DATA / UNKNOWN")
    originator: str | None = None
    recipient: str | None = None
    imei: str | None = None
    imsi: str | None = None
    cell_id: str | None = None
    lac: str | None = None
    network_type: str | None = None
    source_operator: str | None = None
    source_file: str | None = None
    # Provenance references into Developer 1 (c01_view source only; null for the legacy table).
    source_file_id: str | None = Field(None, description="D1 source file id (= C-04 evidence id)")
    source_row_number: int | None = Field(None, description="Row/element number inside that file")
    source_record_ref: str | None = Field(None, description="Operator-supplied record id; not unique")
    # Legacy aliases kept for the original /api/cdr/search contract.
    timestamp: datetime | None = None
    tower_id: str | None = None
    operator: str | None = None


class CdrRecordDetail(CdrRecord):
    source_row: dict[str, Any] | None = Field(
        None, description="Original source values exactly as imported (if captured)."
    )
    ingested_at: datetime | None = None


class SearchResponse(BaseModel):
    case_id: str
    items: list[CdrRecord]
    total: int
    page: int
    page_size: int
    total_pages: int
    sort_by: str
    sort_order: str
    applied_filters: dict[str, Any]
    geo_filter: dict[str, Any] | None = None
    # Legacy fields from the original contract.
    count: int
    limit: int
    offset: int
    records: list[CdrRecord]


class CaseInfo(BaseModel):
    case_id: str
    created_at: datetime | None = None
    record_count: int
    first_record_at: datetime | None = None
    last_record_at: datetime | None = None


class CaseListResponse(BaseModel):
    items: list[CaseInfo]


class FilterOptionsResponse(BaseModel):
    case_id: str
    call_type: list[str]
    network_type: list[str]
    operator: list[str]
    lac: list[str]
    directions: list[str] = ["incoming", "outgoing", "unknown"]
    comm_categories: list[str] = ["call", "sms", "data", "unknown"]


class AuditEvent(BaseModel):
    event_id: int
    occurred_at: datetime
    analyst_id: str
    auth_mode: str
    case_id: str | None
    action_type: str
    resource: str
    parameters: dict[str, Any]
    result_count: int | None
    outcome: str


class AuditListResponse(BaseModel):
    case_id: str
    items: list[AuditEvent]
    total: int
