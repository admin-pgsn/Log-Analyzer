"""Response models for the analytics endpoints. Every analytical result keeps
references to the CDR records that support it (``*record_ids``)."""

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field


class TimeWindow(BaseModel):
    start: datetime | None = None
    end: datetime | None = None
    timezone: str


# ----------------------------------------------------------------- summary
class SummaryResponse(BaseModel):
    case_id: str
    number: str | None
    window: TimeWindow
    summary: dict[str, Any]


# ------------------------------------------------------------------- graph
class GraphNode(BaseModel):
    id: str
    label: str
    raw_values: list[str]
    is_focus: bool
    observed_role: Literal["served_subscriber", "counterparty_only"]
    identity_status: Literal["verified", "unverified"]
    identity: dict[str, Any] | None = None
    record_count: int
    in_degree: int
    out_degree: int
    # The analyst's own designation (not proven by the data); None = no label.
    analyst_label: Literal["suspect", "associate", "person_of_interest"] | None = None
    analyst_label_note: str | None = None
    analyst_label_set_by: str | None = None
    analyst_label_set_at: datetime | None = None


class GraphEdge(BaseModel):
    id: str
    source: str
    target: str
    direction_known: bool
    record_count: int
    call_count: int
    sms_count: int
    other_count: int
    total_duration_seconds: int
    first_observed: datetime
    last_observed: datetime
    record_ids: list[str]
    record_ids_truncated: bool


class GraphResponse(BaseModel):
    case_id: str
    focus_number: str | None
    window: TimeWindow
    nodes: list[GraphNode]
    edges: list[GraphEdge]
    truncated: bool
    direction_note: str
    identity_note: str


# ------------------------------------------------------------------- links
class LinkEntity(BaseModel):
    id: str
    entity_type: Literal["number", "imei", "imsi"]
    value: str
    depth: int
    is_start: bool
    # The analyst's own designation of this number (numbers only); not proven by the records.
    analyst_label: Literal["suspect", "associate", "person_of_interest"] | None = None
    analyst_label_note: str | None = None


class Relationship(BaseModel):
    source: str
    target: str
    relationship_type: str
    observation: Literal["direct", "inferred"]
    strength: int = Field(description="Number of supporting records (direct) or weakest link on the path (inferred)")
    strength_score: float = Field(description="0..1, relative to the strongest relationship in this result")
    supporting_record_ids: list[str]
    supporting_record_count: int
    first_observed: datetime | None
    last_observed: datetime | None
    traversal_depth: int
    path: list[str] | None = None
    path_relationship_types: list[str] | None = None
    caveat: str | None = None


class PersonOfInterestLink(BaseModel):
    """How a labelled number (suspect / associate / person of interest) is connected to the starting entity."""
    entity_id: str
    value: str
    analyst_label: Literal["suspect", "associate", "person_of_interest"]
    analyst_label_note: str | None = None
    depth: int
    observation: Literal["direct", "inferred"]
    relationship_type: str
    path: list[str]
    strength: int
    supporting_record_ids: list[str]
    supporting_record_count: int
    caveat: str | None = None


class LinksResponse(BaseModel):
    case_id: str
    start_entity: LinkEntity
    max_depth: int
    window: TimeWindow
    entities: list[LinkEntity]
    direct_relationships: list[Relationship]
    inferred_relationships: list[Relationship]
    persons_of_interest: list[PersonOfInterestLink] = []
    truncated: bool
    notes: list[str]


# --------------------------------------------------------------- frequency
class SeriesPoint(BaseModel):
    period: str
    total: int
    incoming: int
    outgoing: int
    unknown_direction: int
    calls: int
    sms: int
    duration_seconds: int


class FrequencyResponse(BaseModel):
    case_id: str
    number: str | None
    window: TimeWindow
    totals: dict[str, Any]
    duration: dict[str, Any]
    daily: list[SeriesPoint]
    weekly: list[SeriesPoint]
    monthly: list[SeriesPoint]
    hourly: list[dict[str, Any]]
    peaks: dict[str, Any]
    notes: list[str]


# ---------------------------------------------------------------- contacts
class TopContact(BaseModel):
    contact_number: str
    raw_values: list[str]
    incoming_count: int
    outgoing_count: int
    unknown_direction_count: int
    total_count: int
    record_count: int  # legacy alias of total_count
    call_count: int
    sms_count: int
    total_duration_seconds: int
    first_observed: datetime
    last_observed: datetime
    supporting_record_ids: list[str]


class TopContactsResponse(BaseModel):
    case_id: str
    searched_number: str | None
    mode: Literal["contacts_of_number", "most_active_numbers"]
    window: TimeWindow
    contacts: list[TopContact]


class SubscriberContactStats(BaseModel):
    count: int
    incoming: int
    outgoing: int
    unknown_direction: int
    total_duration_seconds: int
    first_observed: datetime
    last_observed: datetime
    record_ids: list[str]


class CommonContact(BaseModel):
    contact_number: str
    shared_by: int
    total_count: int
    per_subscriber: dict[str, SubscriberContactStats | None]


class CommonContactsResponse(BaseModel):
    case_id: str
    numbers: list[str]
    min_shared: int
    window: TimeWindow
    common_contacts: list[CommonContact]
    direct_links_between_selected: list[dict[str, Any]]
    subscriber_totals: dict[str, int]
    notes: list[str]


# --------------------------------------------------------------- behaviour
class BehaviourResponse(BaseModel):
    case_id: str
    number: str
    window: TimeWindow
    day_night_definition: dict[str, Any]
    totals: dict[str, Any]
    day_vs_night: dict[str, Any]
    weekday_vs_weekend: dict[str, Any]
    hourly: list[dict[str, Any]]
    weekday_distribution: list[dict[str, Any]]
    call_type_distribution: list[dict[str, Any]]
    direction_distribution: dict[str, int]
    daily: list[dict[str, Any]]
    period: Literal["week", "month"]
    period_comparison: list[dict[str, Any]]
    frequency_changes: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    data_sufficiency: dict[str, Any]


# ----------------------------------------------------------------- devices
class AssociationItem(BaseModel):
    value: str
    record_count: int
    first_observed: datetime
    last_observed: datetime
    supporting_record_ids: list[str]


class NumberDevices(BaseModel):
    number: str
    imei_count: int
    imsi_count: int
    multiple_imeis: bool
    imeis: list[AssociationItem]
    imsis: list[AssociationItem]
    records_without_imei: int
    timeline: list[dict[str, Any]]
    changes: int


class ImeiNumbers(BaseModel):
    imei: str
    number_count: int
    multiple_numbers: bool
    numbers: list[AssociationItem]


class DeviceAssociationsResponse(BaseModel):
    case_id: str
    window: TimeWindow
    filters: dict[str, Any]
    number_to_imeis: list[NumberDevices]
    imei_to_numbers: list[ImeiNumbers]
    shared_imeis: list[ImeiNumbers]
    numbers_with_multiple_imeis: list[str]
    graph: dict[str, Any]
    notes: list[str]


# --------------------------------------------------------------- anomalies
class AnomalyFinding(BaseModel):
    finding_id: str
    anomaly_type: str
    severity: Literal["low", "medium", "high"]
    title: str
    description: str
    detection_reason: str
    entity: dict[str, str]
    observation_start: datetime | None
    observation_end: datetime | None
    supporting_record_ids: list[str]
    supporting_record_count: int
    detection_method: str
    thresholds: dict[str, Any]
    confidence: Literal["low", "medium", "high"]
    evidence_quality: str


class AnomaliesResponse(BaseModel):
    case_id: str
    number: str | None
    window: TimeWindow
    records_evaluated: int
    findings: list[AnomalyFinding]
    insufficient_data: list[dict[str, Any]]
    rules_evaluated: list[dict[str, Any]]
    thresholds: dict[str, Any]
    disclaimer: str


class GeoStatusResponse(BaseModel):
    available: bool
    provider: str
    reason: str | None = None
    owner: str = "Developer 3 (tower master data & geographic analysis)"
    expected_contract: dict[str, Any]


