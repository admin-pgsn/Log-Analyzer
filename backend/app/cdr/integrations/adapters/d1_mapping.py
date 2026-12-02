"""Developer 1 ``c01.v1`` row -> D3 ``CdrRecord`` mapping (IB-1, database-free).

Source of truth: ``integration/CONTRACT_MATRIX.md`` sections 2-3 and
``integration/IB1_DECISION_BRIEF.md`` section 4. Approved IB-1 decisions:

* The shared contract is ``c01.v1`` (major 1). ``c01.v0`` is the legacy D3-only SAMPLE
  version: rows that carry it are refused, never re-labelled as ``c01.v1``.
* Three tiers for bad data:

  - **field** - an invalid optional value (phone number, IMEI, IMSI, raw cell values,
    operator code, ...) is dropped; the record is kept; the drop is counted by field name;
  - **record** - a record without a UTC start time, marked ``out_of_range`` by Developer 1,
    longer than seven days, or without any valid party identifier is excluded and counted
    by reason;
  - **call** - a real contract breach (another case's row, an unknown or legacy contract
    version, a row that does not have the contract's shape) fails the whole call with
    ``SourceContractViolation``.

* Counts use a closed set of reason names (``ExclusionReason`` / ``DroppedField``); raw
  values never appear in counts, exceptions or logs (rule O-8 extended to values).
* Consumers never re-normalise identifiers. ``a_party`` / ``b_party`` are Developer 1's
  canonical values under the row's own ``msisdn_rule_version``, which must be in the supported
  registry (``country_profile.MSISDN_RULES``): ``in-msisdn.v1`` (India, current: ``91`` plus a
  10-digit mobile number starting 6-9) or ``np-msisdn.v1`` (Nepal, legacy: ``977`` plus a
  10-digit mobile number). A value that does not have the form of ITS OWN row's rule is dropped,
  never repaired and never re-read under the other rule. Rows are never relabelled: a Nepal row
  stays ``np-msisdn.v1`` and an India row stays ``in-msisdn.v1``, and one answer may mix both.
  A missing canonical value is counted by fixed reason (``missing.<party>.no_canonical`` when
  the original value exists, ``missing.<party>.not_supplied`` when it does not). A canonical
  value without a rule version, or with a rule version that is not in the registry, is a
  contract breach (whole call).
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum
from typing import Any

from pydantic import Field, TypeAdapter, ValidationError

from app.cdr.integrations.country_profile import (
    MSISDN_RULES,
    is_canonical_for_rule,
    is_supported_rule,
)
from app.cdr.integrations.models import (
    SCHEMA_VERSION_PATTERN,
    AttributionRole,
    CdrRecord,
    ProviderModel,
    RefId,
    Timestamp,
    _error_summary,
    canonical_identifier,
)
from app.cdr.integrations.sources import SourceContractViolation
from app.cdr.security.pseudonymisation import IdentifierType

CONTRACT_FAMILY = "c01"
CONTRACT_MAJOR = 1
LEGACY_MAJOR = 0
MAX_DURATION_SECONDS = 7 * 86400  # D3 cap (CdrRecord.duration_seconds, OPEN-07)
MAX_ROWS_PER_CALL = 200_000  # in-memory skeleton limit (D2 analytics ceiling)
OFFSET_MINUTES_RANGE = (-12 * 60, 14 * 60)
OUT_OF_RANGE = "out_of_range"
# Supported canonical-phone rules come from the registry; the canonical pattern of each rule is
# checked per row (``country_profile.is_canonical_for_rule``).
SUPPORTED_MSISDN_RULES = frozenset(MSISDN_RULES)
_RAW_VALUE_MAX = 32  # same limit as models.RawValue
_DIRECTIONS = frozenset({"incoming", "outgoing"})
_SERVICE_TYPES = frozenset({"voice", "sms", "data"})
_REF_ADAPTER: TypeAdapter[str] = TypeAdapter(RefId)


class ExclusionReason(StrEnum):
    """Why a whole record was excluded (record tier). Closed set - never values."""

    TIME_UNKNOWN = "excluded.time_unknown"
    OUT_OF_RANGE = "excluded.out_of_range"
    DURATION_OVER_7_DAYS = "excluded.duration_over_7_days"
    NO_VALID_PARTY = "excluded.no_valid_party_identifier"


class DroppedField(StrEnum):
    """Which field was dropped from a kept record (field tier). Closed set - never values."""

    A_PARTY = "dropped.a_party"
    B_PARTY = "dropped.b_party"
    IMEI = "dropped.imei"
    IMSI = "dropped.imsi"
    CELL_RAW = "dropped.cell_raw"
    AREA_CODE_RAW = "dropped.area_code_raw"
    NETWORK_TYPE_RAW = "dropped.network_type_raw"
    MCC = "dropped.mcc"
    MNC = "dropped.mnc"
    OPERATOR = "dropped.operator"
    DIRECTION = "dropped.direction"
    SERVICE_TYPE = "dropped.service_type"
    EVENT_END = "dropped.event_end"
    START_OFFSET = "dropped.event_start_offset"
    CELL_ATTRIBUTION = "dropped.cell_attribution"


class MissingValue(StrEnum):
    """A kept record without a canonical phone number (OPEN-02). Closed set - never values."""

    A_PARTY_NO_CANONICAL = "missing.a_party.no_canonical"
    A_PARTY_NOT_SUPPLIED = "missing.a_party.not_supplied"
    B_PARTY_NO_CANONICAL = "missing.b_party.no_canonical"
    B_PARTY_NOT_SUPPLIED = "missing.b_party.not_supplied"


class D1CdrRowV1(ProviderModel):
    """Shape of one row of Developer 1's ``c01.v1`` projection (CONTRACT_MATRIX section 2).

    Only STRUCTURE is enforced here (a failure is a contract breach of the whole call).
    Values that may be dropped or excluded are typed loosely and judged in ``map_row``.
    Fields that D3 does not map are declared so they are not counted as unknown.
    """

    schema_version: str
    record_id: uuid.UUID
    case_id: str = Field(min_length=1, max_length=200)
    import_id: uuid.UUID
    source_file_id: uuid.UUID
    source_row_number: int = Field(ge=1)
    date_range_status: str = Field(min_length=1, max_length=32)

    event_start_utc: Timestamp | None = None
    event_start_offset_minutes: int | None = None
    event_end_utc: Timestamp | None = None
    duration_seconds: int | None = Field(default=None, ge=0)

    direction: str | None = None
    service_type: str | None = None
    a_party: str | None = None  # canonical value under this row's msisdn_rule_version
    b_party: str | None = None
    msisdn_rule_version: str | None = None
    imei: str | None = None
    imsi: str | None = None
    cell_raw: str | None = None
    area_code_raw: str | None = None
    network_type_raw: str | None = None
    mcc: str | None = None
    mnc: str | None = None
    operator_raw: str | None = None
    cell_attribution: str | None = None

    # In the contract but not mapped into CdrRecord (display / provenance inside D1).
    source_record_ref: Any = None
    source_file_name: Any = None
    record_fingerprint: Any = None
    event_start_local: Any = None
    event_start_tz_source: Any = None
    call_type_raw: Any = None
    a_party_raw: Any = None
    b_party_raw: Any = None
    network_generation: Any = None
    ingested_at: Any = None


@dataclass(frozen=True)
class MappedRow:
    """Outcome for one row: a kept record (maybe with dropped fields) or an exclusion."""

    record: CdrRecord | None
    excluded: ExclusionReason | None
    dropped: tuple[DroppedField, ...]
    event_start_utc: datetime | None
    missing: tuple[MissingValue, ...] = ()
    # Rule version the kept MSISDN identifiers were written under (None when none was kept).
    # Informational: identifiers are never converted between rules.
    msisdn_rule_version: str | None = None


@dataclass(frozen=True)
class MappingResult:
    rows: tuple[MappedRow, ...]
    unknown_fields: dict[str, int]


def check_contract_version(value: object) -> str:
    """Accept ``c01.v1`` (and additive minors ``c01.v1.N``) only. Never converts versions."""
    match = SCHEMA_VERSION_PATTERN.fullmatch(value) if isinstance(value, str) else None
    if match is None or match["family"] != CONTRACT_FAMILY:
        raise SourceContractViolation("schema_version must be c01.v1")
    major = int(match["major"])
    if major == LEGACY_MAJOR:
        raise SourceContractViolation("legacy c01.v0 is not accepted from Developer 1")
    if major != CONTRACT_MAJOR:
        raise SourceContractViolation("unknown c01 contract version")
    return value  # type: ignore[return-value]


def _identifier_ok(kind: IdentifierType, value: str) -> bool:
    try:
        return canonical_identifier(kind, value) == value
    except ValueError:
        return False


def _raw_ok(value: str) -> bool:
    return len(value) <= _RAW_VALUE_MAX and all(" " <= c <= "~" for c in value)


def _ref_ok(value: str) -> bool:
    try:
        _REF_ADAPTER.validate_python(value)
    except ValidationError:
        return False
    return True


def _check_msisdn_rule(row: D1CdrRowV1) -> None:
    """A canonical phone value is only meaningful under a rule version of the registry."""
    version = row.msisdn_rule_version
    if version is not None and not is_supported_rule(version):
        raise SourceContractViolation("unknown msisdn rule version")
    if version is None and (row.a_party is not None or row.b_party is not None):
        raise SourceContractViolation("canonical msisdn without a rule version")


def _supplied(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _missing(row: D1CdrRowV1) -> list[MissingValue]:
    missing: list[MissingValue] = []
    for canonical, raw, no_canonical, not_supplied in (
        (
            row.a_party,
            row.a_party_raw,
            MissingValue.A_PARTY_NO_CANONICAL,
            MissingValue.A_PARTY_NOT_SUPPLIED,
        ),
        (
            row.b_party,
            row.b_party_raw,
            MissingValue.B_PARTY_NO_CANONICAL,
            MissingValue.B_PARTY_NOT_SUPPLIED,
        ),
    ):
        if canonical is None:
            missing.append(no_canonical if _supplied(raw) else not_supplied)
    return missing


def _msisdn_ok(value: str, rule_version: str | None) -> bool:
    """The value has the canonical form of THIS row's rule (never the other rule's)."""
    return is_canonical_for_rule(rule_version, value) and _identifier_ok(
        IdentifierType.MSISDN, value
    )


def _parties(row: D1CdrRowV1, dropped: list[DroppedField]) -> list[dict[str, Any]]:
    a_ids: list[dict[str, str]] = []
    b_ids: list[dict[str, str]] = []
    for value, kind, target, reason in (
        (row.a_party, IdentifierType.MSISDN, a_ids, DroppedField.A_PARTY),
        (row.imei, IdentifierType.IMEI, a_ids, DroppedField.IMEI),
        (row.imsi, IdentifierType.IMSI, a_ids, DroppedField.IMSI),
        (row.b_party, IdentifierType.MSISDN, b_ids, DroppedField.B_PARTY),
    ):
        if value is None:
            continue
        valid = (
            _msisdn_ok(value, row.msisdn_rule_version)
            if kind is IdentifierType.MSISDN
            else _identifier_ok(kind, value)
        )
        if valid:
            target.append({"kind": kind.value, "value": value})
        else:
            dropped.append(reason)
    parties = []
    if a_ids:
        parties.append({"role": "a_party", "identifiers": a_ids})
    if b_ids:
        parties.append({"role": "b_party", "identifiers": b_ids})
    return parties


def _cells(row: D1CdrRowV1, dropped: list[DroppedField]) -> list[dict[str, Any]]:
    raw: dict[str, str] = {}
    for value, name, reason in (
        (row.network_type_raw, "network_type_raw", DroppedField.NETWORK_TYPE_RAW),
        (row.mcc, "mcc_raw", DroppedField.MCC),
        (row.mnc, "mnc_raw", DroppedField.MNC),
        (row.area_code_raw, "area_code_raw", DroppedField.AREA_CODE_RAW),
        (row.cell_raw, "cell_id_raw", DroppedField.CELL_RAW),
    ):
        if value is None:
            continue
        if _raw_ok(value):
            raw[name] = value
        else:
            dropped.append(reason)
    # Canonical cell identity needs structured fields D1 does not supply yet (OPEN-04).
    return [{"position": "start", "raw": raw}] if raw else []


def _attribution(row: D1CdrRowV1, dropped: list[DroppedField]) -> dict[str, str]:
    value = row.cell_attribution
    if value is not None and value in {r.value for r in AttributionRole}:
        return {"party_role": value, "basis": "d1_declared"}
    if value is not None:
        dropped.append(DroppedField.CELL_ATTRIBUTION)
    # D3 never assumes whose location a cell describes (OPEN-09).
    return {"party_role": AttributionRole.UNKNOWN.value, "basis": "not_supplied"}


def _times(
    row: D1CdrRowV1, start_utc: datetime, dropped: list[DroppedField]
) -> tuple[datetime, datetime | None]:
    tz: timezone = UTC
    offset = row.event_start_offset_minutes
    if offset is not None:
        if OFFSET_MINUTES_RANGE[0] <= offset <= OFFSET_MINUTES_RANGE[1]:
            tz = timezone(timedelta(minutes=offset))
        else:
            dropped.append(DroppedField.START_OFFSET)
    start = start_utc.astimezone(tz)  # same instant, shown with the source offset
    end = row.event_end_utc
    if end is not None and end < start_utc:
        dropped.append(DroppedField.EVENT_END)
        end = None
    return start, (end.astimezone(tz) if end is not None else None)


def map_row(raw: object, case_id: str, unknown: Counter[str] | None = None) -> MappedRow:
    """Map one ``c01.v1`` row for ``case_id``. Raises ``SourceContractViolation`` on breach."""
    if not isinstance(raw, Mapping):
        raise SourceContractViolation("row is not an object")
    check_contract_version(raw.get("schema_version"))
    context = {"unknown": unknown if unknown is not None else Counter()}
    try:
        row = D1CdrRowV1.model_validate(dict(raw), context=context)
    except ValidationError as exc:
        raise SourceContractViolation(f"row invalid: {_error_summary(exc)}") from None
    if row.case_id != case_id:
        raise SourceContractViolation("provider returned data of another case")
    _check_msisdn_rule(row)

    start_utc = row.event_start_utc.astimezone(UTC) if row.event_start_utc else None
    if start_utc is None:
        return MappedRow(None, ExclusionReason.TIME_UNKNOWN, (), None)
    if row.date_range_status == OUT_OF_RANGE:
        return MappedRow(None, ExclusionReason.OUT_OF_RANGE, (), start_utc)
    if row.duration_seconds is not None and row.duration_seconds > MAX_DURATION_SECONDS:
        return MappedRow(None, ExclusionReason.DURATION_OVER_7_DAYS, (), start_utc)

    dropped: list[DroppedField] = []
    parties = _parties(row, dropped)
    if not parties:
        return MappedRow(None, ExclusionReason.NO_VALID_PARTY, (), start_utc)
    start, end = _times(row, start_utc, dropped)

    direction = row.direction
    if direction is not None and direction not in _DIRECTIONS:
        dropped.append(DroppedField.DIRECTION)
        direction = None
    event_type = row.service_type if row.service_type in _SERVICE_TYPES else "other"
    if row.service_type is not None and row.service_type not in _SERVICE_TYPES:
        dropped.append(DroppedField.SERVICE_TYPE)
    operator = row.operator_raw
    if operator is not None and not _ref_ok(operator):
        dropped.append(DroppedField.OPERATOR)  # free text; C-03 operator codes are OPEN
        operator = None

    evidence_id = str(row.source_file_id)
    record = {
        "schema_version": raw["schema_version"],
        "record_id": str(row.record_id),
        "case_id": row.case_id,
        "evidence_id": evidence_id,
        "import_id": str(row.import_id),
        "source_record_ref": {"evidence_id": evidence_id, "row_number": row.source_row_number},
        "event_type": event_type,
        "direction_raw": direction,
        "event_start": start,
        "event_end": end,
        "duration_seconds": row.duration_seconds,
        "parties": parties,
        "cells": _cells(row, dropped),
        "cell_attribution": _attribution(row, dropped),
        "operator_code": operator,
    }
    try:
        mapped = CdrRecord.model_validate(record)
    except ValidationError as exc:  # defensive: the mapping above must always be valid
        raise SourceContractViolation(f"mapped record invalid: {_error_summary(exc)}") from None
    kept_msisdn = any(
        i.kind is IdentifierType.MSISDN for p in mapped.parties for i in p.identifiers
    )
    return MappedRow(
        mapped,
        None,
        tuple(dropped),
        start_utc,
        tuple(_missing(row)),
        row.msisdn_rule_version if kept_msisdn else None,
    )


def map_rows(rows: Iterable[object], case_id: str) -> MappingResult:
    """Map all rows of one provider answer. Any breach fails the WHOLE answer."""
    unknown: Counter[str] = Counter()
    mapped: list[MappedRow] = []
    seen: set[str] = set()
    for index, raw in enumerate(rows):
        if index >= MAX_ROWS_PER_CALL:
            raise SourceContractViolation(f"more than {MAX_ROWS_PER_CALL} rows in one answer")
        result = map_row(raw, case_id, unknown)
        if result.record is not None:
            if result.record.record_id in seen:
                raise SourceContractViolation("provider returned a record id twice")
            seen.add(result.record.record_id)
        mapped.append(result)
    return MappingResult(tuple(mapped), dict(sorted(unknown.items())))


def sorted_counts(counter: Mapping[str, int]) -> dict[str, int]:
    """Deterministic order (by reason name) for counts returned to callers."""
    return {key: counter[key] for key in sorted(counter) if counter[key]}
