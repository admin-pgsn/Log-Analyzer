"""Data models for the Step 8 data ports (field names PROPOSED, to confirm with each team).

Validation rules (Step 8 decisions):

* O-5 - every timestamp must carry an explicit UTC offset; naive timestamps are rejected.
* O-8 - unknown provider fields are ignored but COUNTED (``parse_items``) by model and field
  name only (never values); an unknown MAJOR schema version is a contract violation.
* Identifiers (MSISDN, IMEI, IMSI) are canonicalised with the existing validators
  (IMEI Luhn check for 15 digits); error messages never contain submitted values.

Provider models are frozen; query models are built by D3 itself (``extra="forbid"``).
"""

from __future__ import annotations

import re
import uuid
from collections import Counter
from collections.abc import Iterable
from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    AwareDatetime,
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    StringConstraints,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)

from app.cdr.domain.hashing import canonical_json
from app.cdr.integrations.sources import SourceContractViolation
from app.cdr.schemas.validators import CaseId, luhn_ok
from app.cdr.security.pseudonymisation import IdentifierType, InvalidIdentifier, canonicalize

# --------------------------------------------------------------------------------------
# Shared field types
# --------------------------------------------------------------------------------------

_OFFSET_SUFFIX = re.compile(r"(Z|z|[+-]\d{2}:?\d{2})$")


def _require_offset(value: object) -> object:
    """Decision O-5: timestamps without an explicit offset are rejected (never guessed)."""
    if isinstance(value, datetime):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("timestamp must include an explicit UTC offset")
        return value
    if isinstance(value, str) and "T" in value and _OFFSET_SUFFIX.search(value.strip()):
        return value
    raise ValueError("timestamp must be an ISO 8601 date-time with an explicit UTC offset")


Timestamp = Annotated[AwareDatetime, BeforeValidator(_require_offset)]
RefId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")]
SubjectRef = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")]
Code = Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]
RawValue = Annotated[str, StringConstraints(pattern=r"^[\x20-\x7e]{0,32}$")]
Sha256Hex = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]

SAFE_FIELD_NAME = re.compile(r"^[a-z][a-z0-9_]{0,63}$")
SCHEMA_VERSION_PATTERN = re.compile(
    r"^(?P<family>[a-z][a-z0-9]{1,15})\.v(?P<major>\d{1,3})(?:\.\d{1,3})?$"
)
# Supported MAJOR versions per contract family. Anything else is a contract violation.
SUPPORTED_MAJORS: dict[str, frozenset[int]] = {
    # CDR records (C-01): v0 = legacy D3-only SAMPLE format; v1 = shared contract agreed for
    # IB-1 (Developer 1 view). The dev1_db_view adapter itself accepts v1 only.
    "c01": frozenset({0, 1}),
    "c04": frozenset({0, 1}),  # evidence (C-04); v1 = D1 view cdr_contract.source_files_v1 (C-06)
    "c05": frozenset({0}),  # audit query (C-05)
    "c06": frozenset({0, 1}),  # custody query (C-06); v1 = D1 view cdr_contract.custody_events_v1
    "c07": frozenset({0}),  # findings (C-07)
}
MAX_JSON_FIELD_BYTES = 256 * 1024
MAX_ITEMS_PER_CALL = 5000
# Same identifier-like pattern as the Step 7 log redaction (UUIDs and hashes stay valid).
IDENTIFIER_LIKE = re.compile(r"(?<![0-9A-Za-z-])\d{7,}(?![0-9A-Za-z-])")


def _json_size_ok(value: dict[str, Any]) -> dict[str, Any]:
    if len(canonical_json(value)) > MAX_JSON_FIELD_BYTES:
        raise ValueError(f"object larger than {MAX_JSON_FIELD_BYTES} bytes")
    return value


def check_schema_version(value: object, family: str) -> str:
    """Accept ``<family>.v<major>[.<minor>]`` with a supported major; raise otherwise."""
    match = SCHEMA_VERSION_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None or match["family"] != family:
        raise ValueError(f"schema_version must be '{family}.v<major>'")
    if int(match["major"]) not in SUPPORTED_MAJORS[family]:
        raise ValueError(f"unsupported major schema version for {family}")
    return value  # type: ignore[return-value]


# --------------------------------------------------------------------------------------
# Base classes
# --------------------------------------------------------------------------------------


class ProviderModel(BaseModel):
    """Data received FROM another module. Unknown fields are ignored but counted (O-8)."""

    model_config = ConfigDict(frozen=True, extra="ignore", hide_input_in_errors=True)

    @model_validator(mode="before")
    @classmethod
    def _count_unknown_fields(cls, data: Any, info: ValidationInfo) -> Any:
        counter = info.context.get("unknown") if isinstance(info.context, dict) else None
        if isinstance(data, dict) and isinstance(counter, Counter):
            known = set(cls.model_fields)
            for key in data:
                if key not in known:
                    name = key if isinstance(key, str) and SAFE_FIELD_NAME.fullmatch(key) else "?"
                    counter[f"{cls.__name__}.{name}"] += 1
        return data


class VersionedProviderModel(ProviderModel):
    SCHEMA_FAMILY: ClassVar[str] = ""
    schema_version: str

    @field_validator("schema_version")
    @classmethod
    def _schema(cls, value: str) -> str:
        return check_schema_version(value, cls.SCHEMA_FAMILY)


class D3Model(BaseModel):
    """Objects built BY D3 (queries, notifications): strict, frozen, no unknown fields."""

    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


MAX_SUMMARY = 90  # the sanitised safe_detail keeps at most 120 characters


def _error_summary(exc: ValidationError) -> str:
    """Field paths and error types only (never input values), short enough to be kept."""
    parts: list[str] = []
    for error in exc.errors(include_input=False)[:3]:
        loc = ".".join(
            str(p) for p in error["loc"] if isinstance(p, int) or SAFE_FIELD_NAME.fullmatch(str(p))
        )
        part = f"{loc or 'item'} {error['type']}"
        if parts and len("; ".join([*parts, part])) > MAX_SUMMARY:
            break
        parts.append(part[:MAX_SUMMARY])
    return "; ".join(parts)


def parse_items[M: ProviderModel](
    model: type[M], raw_items: Iterable[Any]
) -> tuple[tuple[M, ...], dict[str, int]]:
    """Validate provider items. Any invalid item fails the WHOLE call (no partial results).

    Returns the items and the unknown-field counts (names only, decision O-8).
    """
    counter: Counter[str] = Counter()
    items: list[M] = []
    for index, raw in enumerate(raw_items):
        if index >= MAX_ITEMS_PER_CALL:
            raise SourceContractViolation(f"more than {MAX_ITEMS_PER_CALL} items in one answer")
        try:
            items.append(model.model_validate(raw, context={"unknown": counter}))
        except ValidationError as exc:
            raise SourceContractViolation(f"item {index} invalid: {_error_summary(exc)}") from None
    return tuple(items), dict(counter)


def parse_item[M: ProviderModel](model: type[M], raw: Any) -> tuple[M, dict[str, int]]:
    items, unknown = parse_items(model, [raw])
    return items[0], unknown


# --------------------------------------------------------------------------------------
# C-01 CDR records
# --------------------------------------------------------------------------------------


class PartyRole(StrEnum):
    A_PARTY = "a_party"
    B_PARTY = "b_party"
    OTHER = "other"


class CdrEventType(StrEnum):
    VOICE = "voice"
    SMS = "sms"
    DATA = "data"
    OTHER = "other"


class AttributionRole(StrEnum):
    """Whose location the cell values describe (v2.1 rule: D3 never assumes)."""

    A_PARTY = "a_party"
    B_PARTY = "b_party"
    TARGET = "target"
    UNKNOWN = "unknown"


class PartyIdentifier(ProviderModel):
    """One identifier of a party, canonicalised (MSISDN, IMEI with Luhn check, IMSI).

    INBOUND data only: provider models are never response models. API responses must wrap
    identifiers in ``MaskedIdentifier`` (Step 7 repository rule, unchanged).
    """

    kind: IdentifierType
    value: str = Field(max_length=32)

    @model_validator(mode="after")
    def _canonical(self) -> PartyIdentifier:
        if canonical_identifier(self.kind, self.value) != self.value:
            raise ValueError("identifier is not in canonical form")
        return self


class Party(ProviderModel):
    role: PartyRole
    identifiers: tuple[PartyIdentifier, ...] = Field(min_length=1, max_length=3)

    @model_validator(mode="after")
    def _one_per_kind(self) -> Party:
        kinds = [i.kind for i in self.identifiers]
        if len(kinds) != len(set(kinds)):
            raise ValueError("a party has at most one identifier of each kind")
        return self


class CellRaw(ProviderModel):
    """Values exactly as supplied by the operator file (kept for evidence fidelity)."""

    network_type_raw: RawValue | None = None
    mcc_raw: RawValue | None = None
    mnc_raw: RawValue | None = None
    area_code_raw: RawValue | None = None
    cell_id_raw: RawValue | None = None
    encoding: Literal["decimal", "hex", "combined"] | None = None


# generation -> (area code type, allowed cell id kinds, area code max)
_GENERATIONS: dict[str, tuple[str, frozenset[str], int]] = {
    "2G": ("LAC", frozenset({"ci16"}), 0xFFFF),
    "3G": ("LAC", frozenset({"cid16", "ucid28"}), 0xFFFF),
    "4G": ("TAC", frozenset({"eci28"}), 0xFFFF),
    "5G": ("TAC", frozenset({"nci36"}), 0xFFFFFF),
}
_CELL_KIND_MAX = {
    "ci16": 0xFFFF,
    "cid16": 0xFFFF,
    "ucid28": 0xFFFFFFF,
    "eci28": 0xFFFFFFF,
    "nci36": 0xFFFFFFFFF,
}


class CellCanonical(ProviderModel):
    """Canonical cell identity (C-02 PROPOSED, plan section 5.3). MNC keeps leading zeros."""

    network_generation: Literal["2G", "3G", "4G", "5G"]
    mcc: Annotated[str, StringConstraints(pattern=r"^\d{3}$")]
    mnc: Annotated[str, StringConstraints(pattern=r"^\d{2,3}$")]
    area_code_type: Literal["LAC", "TAC"]
    area_code: int | None = Field(default=None, ge=0)
    cell_id_kind: Literal["ci16", "cid16", "ucid28", "eci28", "nci36"]
    cell_identity: int = Field(ge=0)

    @model_validator(mode="after")
    def _consistent(self) -> CellCanonical:
        area_type, kinds, area_max = _GENERATIONS[self.network_generation]
        if self.area_code_type != area_type:
            raise ValueError("area_code_type does not match the network generation")
        if self.cell_id_kind not in kinds:
            raise ValueError("cell_id_kind does not match the network generation")
        if self.area_code is not None and self.area_code > area_max:
            raise ValueError("area_code out of range")
        if self.cell_identity > _CELL_KIND_MAX[self.cell_id_kind]:
            raise ValueError("cell_identity out of range")
        return self


class CellObservation(ProviderModel):
    position: Literal["start", "end"]
    raw: CellRaw
    canonical: CellCanonical | None = None


class CellAttribution(ProviderModel):
    party_role: AttributionRole
    basis: Code


class SourceRecordRef(ProviderModel):
    evidence_id: RefId
    row_number: int | None = Field(default=None, ge=1)


class CdrRecord(VersionedProviderModel):
    SCHEMA_FAMILY: ClassVar[str] = "c01"

    record_id: RefId
    case_id: CaseId
    evidence_id: RefId | None = None
    import_id: RefId | None = None
    source_record_ref: SourceRecordRef | None = None
    event_type: CdrEventType
    direction_raw: RawValue | None = None
    event_start: Timestamp
    event_end: Timestamp | None = None
    duration_seconds: int | None = Field(default=None, ge=0, le=7 * 86400)
    parties: tuple[Party, ...] = Field(min_length=1, max_length=10)
    cells: tuple[CellObservation, ...] = Field(default=(), max_length=4)
    cell_attribution: CellAttribution
    operator_code: RefId | None = None

    @model_validator(mode="after")
    def _times(self) -> CdrRecord:
        if self.event_end is not None and self.event_end < self.event_start:
            raise ValueError("event_end is before event_start")
        return self


def canonical_identifier(kind: IdentifierType, value: str) -> str:
    try:
        canonical = canonicalize(kind, value)
    except InvalidIdentifier as exc:
        raise ValueError(str(exc)) from None
    if kind is IdentifierType.IMEI and len(canonical) == 15 and not luhn_ok(canonical):
        raise ValueError("imei check digit is invalid")
    return canonical


class EntitySummary(VersionedProviderModel):
    """One identifier present in a case (``list_entities`` - D3 PROPOSAL O-6)."""

    SCHEMA_FAMILY: ClassVar[str] = "c01"

    case_id: CaseId
    kind: IdentifierType
    value: str = Field(max_length=32)
    record_count: int = Field(ge=1)
    first_seen: Timestamp
    last_seen: Timestamp

    @model_validator(mode="after")
    def _canonical(self) -> EntitySummary:
        if canonical_identifier(self.kind, self.value) != self.value:
            raise ValueError("value is not in canonical form")
        if self.last_seen < self.first_seen:
            raise ValueError("last_seen is before first_seen")
        return self


# --------------------------------------------------------------------------------------
# C-04 evidence
# --------------------------------------------------------------------------------------


class EvidenceMeta(VersionedProviderModel):
    """Recorded hash = SHA-256 of the ORIGINAL plaintext bytes (rule proposed for C-04)."""

    SCHEMA_FAMILY: ClassVar[str] = "c04"

    evidence_id: RefId
    case_id: CaseId
    recorded_sha256: Sha256Hex
    hash_algorithm: Literal["sha-256"]
    size_bytes: int = Field(ge=0)
    received_at: Timestamp
    intake_ref: RefId | None = None
    media_type: Annotated[str, StringConstraints(pattern=r"^[a-z]+/[a-z0-9.+-]{1,64}$")] | None = (
        None
    )


# --------------------------------------------------------------------------------------
# C-07 findings
# --------------------------------------------------------------------------------------


class Finding(VersionedProviderModel):
    SCHEMA_FAMILY: ClassVar[str] = "c07"

    finding_id: RefId
    case_id: CaseId
    analysis_type: Code
    related_record_ids: tuple[RefId, ...] = Field(default=(), max_length=5000)
    related_evidence_ids: tuple[RefId, ...] = Field(default=(), max_length=500)
    details_schema: Code
    details: dict[str, Any] = Field(default_factory=dict)
    analysis_parameters: dict[str, Any] = Field(default_factory=dict)
    algorithm_version: RawValue
    created_at: Timestamp
    created_by: SubjectRef

    @field_validator("details", "analysis_parameters")
    @classmethod
    def _size(cls, value: dict[str, Any]) -> dict[str, Any]:
        return _json_size_ok(value)


# --------------------------------------------------------------------------------------
# C-05 / C-06 audit and custody events (read side)
# --------------------------------------------------------------------------------------


class EventTarget(ProviderModel):
    type: Code
    id: RefId


class EventView(ProviderModel):
    """One event read from the shared audit (C-05) or custody (C-06) store.

    Mirrors D3's own payload ``d3.event.v0``; ``schema_version`` family is ``c05``/``c06``.
    """

    schema_version: str
    event_id: uuid.UUID
    event_kind: Literal["audit", "custody"]
    event_type: Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_]*(\.[a-z0-9_]+)+$")]
    occurred_at: Timestamp
    source_module: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,16}$")]
    actor: SubjectRef
    case_id: CaseId | None = None
    target: EventTarget
    details: dict[str, Any] = Field(default_factory=dict)
    receipt_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")] | None = None

    @model_validator(mode="after")
    def _schema(self) -> EventView:
        check_schema_version(self.schema_version, "c05" if self.event_kind == "audit" else "c06")
        _json_size_ok(self.details)
        return self


# --------------------------------------------------------------------------------------
# C-12 notifications (built by D3)
# --------------------------------------------------------------------------------------


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    HIGH = "high"
    CRITICAL = "critical"


class Notification(D3Model):
    """A notification D3 sends. Carries NO identifiers, file names or contents."""

    kind: Code
    severity: Severity
    case_id: CaseId | None = None
    reference_type: Code
    reference_id: RefId
    dedup_key: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
    occurred_at: Timestamp

    @model_validator(mode="after")
    def _no_identifiers(self) -> Notification:
        for value in (self.case_id, self.reference_id, self.dedup_key):
            if value and IDENTIFIER_LIKE.search(value):
                raise ValueError("notifications must not contain identifier-like values")
        return self


class NotificationReceipt(ProviderModel):
    receipt_id: Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9._:-]{1,128}$")]
    duplicate: bool = False


# --------------------------------------------------------------------------------------
# Queries (built by D3)
# --------------------------------------------------------------------------------------


class EntityRef(D3Model):
    kind: IdentifierType
    value: str = Field(max_length=32)

    @model_validator(mode="before")
    @classmethod
    def _canonicalise(cls, data: Any) -> Any:
        if isinstance(data, dict) and "kind" in data and isinstance(data.get("value"), str):
            data = {
                **data,
                "value": canonical_identifier(IdentifierType(data["kind"]), data["value"]),
            }
        return data


class CdrQuery(D3Model):
    time_from: Timestamp
    time_to: Timestamp
    entities: tuple[EntityRef, ...] = Field(default=(), max_length=50)
    event_types: tuple[CdrEventType, ...] | None = None
    include_unknown_attribution: bool = False

    @model_validator(mode="after")
    def _range(self) -> CdrQuery:
        if self.time_to <= self.time_from:
            raise ValueError("time_to must be after time_from")
        return self


class FindingQuery(D3Model):
    analysis_types: tuple[Code, ...] | None = None
    created_from: Timestamp | None = None
    created_to: Timestamp | None = None


class EventFilter(D3Model):
    time_from: Timestamp | None = None
    time_to: Timestamp | None = None
    event_types: (
        tuple[Annotated[str, StringConstraints(pattern=r"^[a-z][a-z0-9_.]{1,63}$")], ...] | None
    ) = None
    target_type: Code | None = None
    target_id: RefId | None = None


def query_fingerprint_material(query: D3Model) -> bytes:
    """Canonical bytes of a query (used only as HMAC input; never stored in clear)."""
    return canonical_json({"type": type(query).__name__, "query": query.model_dump(mode="json")})
