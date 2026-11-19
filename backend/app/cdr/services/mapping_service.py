"""Source column → target field mapping.

Targets are the 15 contract fields plus two optional normalization sources:
`call_direction` and `service_type` (map them only when the source has a dedicated
column for them; otherwise both are derived from `call_type` tokens).

Rules:
- A field missing from `explicit` maps to the source column with the same name
  (trimmed, case-insensitive). Normalization-only targets have no name fallback.
- `explicit[field] = "<column>"` maps that column.
- `explicit[field] = None` means **explicitly unmapped**: the field is not read, even
  if a column with the same name exists. Name fallback never overrides this.
"""

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

from app.cdr.models.cdr_record import CONTRACT_FIELDS
from app.cdr.parsers.base_parser import normalize_header_name
from app.cdr.services.normalization_service import (
    _TOKEN_SPLIT,
    DIRECTION_TOKENS,
    SERVICE_TOKENS,
    normalize_duration,
    normalize_timestamp,
)

NORMALIZATION_SOURCES = ("call_direction", "service_type")
MAPPABLE_FIELDS = (*CONTRACT_FIELDS, *NORMALIZATION_SOURCES)


class MappingError(ValueError):
    pass


@dataclass(frozen=True)
class FieldMapping:
    explicit: dict[str, str | None] = field(default_factory=dict)

    def __post_init__(self) -> None:
        unknown = set(self.explicit) - set(MAPPABLE_FIELDS)
        if unknown:
            raise MappingError(f"Unknown target field(s): {', '.join(sorted(unknown))}.")
        targets: dict[str, str] = {}
        for target, source in self.explicit.items():
            if source is None:
                continue  # explicitly unmapped
            key = normalize_header_name(source)
            if not key:
                raise MappingError(f"Source column for '{target}' is empty; use null to unmap.")
            if key in targets:
                raise MappingError(f"'{target}' and '{targets[key]}' map to the same source column.")
            targets[key] = target

    def source_key_for(self, target: str) -> str | None:
        if target in self.explicit:
            source = self.explicit[target]
            return normalize_header_name(source) if source is not None else None
        return normalize_header_name(target) if target in CONTRACT_FIELDS else None

    def resolve(self, source_columns: list[str]) -> tuple[dict[str, str], set[str]]:
        """Return ({target: actual source column}, unmapped source columns)."""
        by_key = {normalize_header_name(c): c for c in source_columns}
        resolved = {}
        for target in MAPPABLE_FIELDS:
            key = self.source_key_for(target)
            actual = by_key.get(key) if key is not None else None
            if actual is not None:
                resolved[target] = actual
        unmapped = set(source_columns) - set(resolved.values())
        return resolved, unmapped

    def as_dict(self) -> dict[str, str | None]:
        """Effective configuration (None = not mapped / explicitly unmapped)."""
        result: dict[str, str | None] = {}
        for target in MAPPABLE_FIELDS:
            if target in self.explicit:
                result[target] = self.explicit[target]
            elif target in CONTRACT_FIELDS:
                result[target] = target
        return result

    def complete(self, columns: list[str],
                 sample_rows: Iterable[Mapping[str, str | None]] = ()) -> tuple["FieldMapping", dict[str, str]]:
        """Auto-map targets that are NOT in `explicit` with the shared suggestion rules
        (exact name → same name ignoring separators → value-checked aliases). Explicit
        choices, including null (= deliberately unmapped), always win, and a column already
        used explicitly is never reused. Returns (completed mapping, {target: auto column})."""
        suggestion = analyse_columns(columns, sample_rows).mapping
        used = {normalize_header_name(c) for c in self.explicit.values() if c}
        auto: dict[str, str] = {}
        for target in MAPPABLE_FIELDS:
            column = suggestion.get(target)
            if target in self.explicit or not column or normalize_header_name(column) in used:
                continue
            auto[target] = column
            used.add(normalize_header_name(column))
        if not auto:
            return self, {}
        return FieldMapping({**auto, **self.explicit}), auto

    @property
    def unmapped_fields(self) -> list[str]:
        return sorted(t for t, s in self.explicit.items() if s is None)


# --- Shared auto-mapping rules (mapping screen AND direct API processing) -------------------
#
# Order per target: 1. exact name (trimmed, case-insensitive, BOM-safe) → 2. same name
# ignoring separators and case ("Record ID") → 3. aliases below. A target is mapped only when
# exactly ONE unused column qualifies; otherwise it is left unmapped and reported as ambiguous.
# Aliases of typed fields are used only when the sampled values have the target's type, so a
# name alone never maps e.g. call identifiers to phone numbers or dates without a time to
# `timestamp`. Text fields (cell, LAC, operator, ...) are mapped by name only.

SUGGESTION_SAMPLE_ROWS = 50  # rows read for value checks (same in preview and processing)
VALUE_SAMPLE_MIN_SHARE = 0.8

FIELD_ALIASES: dict[str, tuple[tuple[str, ...], str | None]] = {
    "a_party": (("caller_id", "calling_id", "calling_number", "originating_number", "a_number",
                 "calling_party_number", "caller_number", "from_number", "caller"), "phone"),
    "b_party": (("called_id", "called_number", "callee_id", "destination_number", "b_number",
                 "called_party_number", "callee_number", "to_number", "dialled_number",
                 "dialed_number", "callee"), "phone"),
    "timestamp": (("start_time", "call_time", "event_date", "event_time", "start_date_time",
                   "start_datetime", "call_start", "call_start_time", "call_date_time",
                   "call_datetime", "event_datetime", "date_time", "datetime"), "timestamp"),
    "duration_seconds": (("duration_sec", "duration_secs", "duration_s", "duration_in_seconds",
                          "call_duration_seconds", "call_duration_sec", "secs", "seconds",
                          "duration", "call_duration", "call_length"), "duration"),
    "record_id": (("cdr_id", "record_number", "record_no", "cdr_number", "cdr_ref"), None),
    "call_type": (("call_category", "type_of_call", "event_type"), None),
    "imei": (("imei_number", "handset_imei", "device_imei"), "imei"),
    "imsi": (("imsi_number", "subscriber_imsi"), "imsi"),
    "tower_id": (("cell_id", "cellid", "cell", "cgi", "ecgi", "cell_global_identity",
                  "tower"), None),
    "lac": (("location_area_code", "lac_id", "lac_code"), None),
    "operator": (("carrier", "network_operator", "operator_name", "service_provider"), None),
    "network_type": (("rat", "radio_access_technology", "technology"), None),
    "call_direction": (("direction", "call_direction_type"), "direction"),
    "service_type": (("service",), "service"),
}
# Duration names without a unit: suggested only for whole numbers and flagged so the analyst
# confirms the values are seconds (the contract field is duration_seconds).
UNITLESS_DURATION_ALIASES = frozenset({"duration", "callduration", "calllength"})

_PHONE_VALUE = re.compile(r"^\+?[0-9]{3,20}$")
_PHONE_SEPARATORS = re.compile(r"[\s\-().]")
_DIGITS_ONLY = re.compile(r"^[0-9]+$")
PHONE_SAMPLE_MIN_SHARE = VALUE_SAMPLE_MIN_SHARE


def _loose_key(name: str) -> str:
    return re.sub(r"[^0-9a-z]", "", normalize_header_name(name))


def _non_empty(values: Iterable[str | None]) -> list[str]:
    return [v.strip() for v in values if v is not None and v.strip()]


def _share(values: Iterable[str | None], test) -> bool:
    sample = _non_empty(values)
    if not sample:
        return False  # nothing to verify: do not guess
    return sum(bool(test(v)) for v in sample) / len(sample) >= VALUE_SAMPLE_MIN_SHARE


def _is_phone(v: str) -> bool:
    return bool(_PHONE_VALUE.match(_PHONE_SEPARATORS.sub("", v)))


def _is_timestamp(v: str) -> bool:
    # A date AND time in a supported format (either date order: the order is chosen per import).
    return any(normalize_timestamp(v, date_order=order).local is not None for order in ("DMY", "MDY"))


def _is_duration(v: str) -> bool:
    return normalize_duration(v)[1] is None


def _digits(lo: int, hi: int):
    return lambda v: bool(_DIGITS_ONLY.match(v)) and lo <= len(v) <= hi


def _has_token(vocabulary: Mapping[str, str]):
    return lambda v: any(t in vocabulary for t in _TOKEN_SPLIT.split(v.casefold()) if t)


VALUE_CHECKS = {
    "phone": _is_phone, "timestamp": _is_timestamp, "duration": _is_duration,
    "imei": _digits(14, 16), "imsi": _digits(6, 15),
    "direction": _has_token(DIRECTION_TOKENS), "service": _has_token(SERVICE_TOKENS),
}


def looks_like_phone_numbers(values: Iterable[str | None]) -> bool:
    return _share(values, _is_phone)


@dataclass(frozen=True)
class ColumnAnalysis:
    mapping: dict[str, str | None]              # target → column (None = no safe suggestion)
    ambiguous: dict[str, list[str]]             # target → candidate columns, none chosen
    unitless_duration: bool = False             # duration suggested from a name without a unit


def analyse_columns(columns: list[str],
                    sample_rows: Iterable[Mapping[str, str | None]] = ()) -> ColumnAnalysis:
    rows = list(sample_rows)
    chosen: dict[str, str] = {}
    ambiguous: dict[str, list[str]] = {}
    used: set[str] = set()
    unitless = False

    def take(target: str, candidates: list[str]) -> bool:
        free = list(dict.fromkeys(c for c in candidates if c not in used))
        if len(free) == 1:
            chosen[target] = free[0]
            used.add(free[0])
            ambiguous.pop(target, None)
            return True
        if len(free) > 1:
            ambiguous[target] = free
        return False

    exact: dict[str, list[str]] = {}
    loose: dict[str, list[str]] = {}
    for column in columns:
        exact.setdefault(normalize_header_name(column), []).append(column)
        loose.setdefault(_loose_key(column), []).append(column)

    for target in MAPPABLE_FIELDS:                                   # 1. exact name
        take(target, exact.get(target, []))
    for target in MAPPABLE_FIELDS:                                   # 2. separators/case
        if target not in chosen and target not in ambiguous:
            take(target, loose.get(_loose_key(target), []))
    for target, (aliases, check) in FIELD_ALIASES.items():           # 3. aliases
        if target in chosen or target in ambiguous:
            continue
        keys = {_loose_key(a) for a in aliases}
        test = VALUE_CHECKS.get(check) if check else None
        candidates = [c for c in columns if c not in used and _loose_key(c) in keys
                      and (test is None or _share((r.get(c) for r in rows), test))]
        if take(target, candidates) and target == "duration_seconds":
            unitless = _loose_key(chosen[target]) in UNITLESS_DURATION_ALIASES
    return ColumnAnalysis(mapping={t: chosen.get(t) for t in MAPPABLE_FIELDS},
                          ambiguous=ambiguous, unitless_duration=unitless)


def suggest_mapping(columns: list[str],
                    sample_rows: Iterable[Mapping[str, str | None]] = ()) -> dict[str, str | None]:
    """Suggested {target: source column or None} (contract fields and optional targets)."""
    return analyse_columns(columns, sample_rows).mapping


def sample_rows(rows: Iterable, limit: int = SUGGESTION_SAMPLE_ROWS) -> tuple[list[str], list[dict]]:
    """Columns (in order) and the first `limit` non-blank rows' values from a parser
    iterator, for value checks. Read errors are left to the real parse."""
    columns: dict[str, None] = {}
    values: list[dict] = []
    try:
        for row in rows:
            if all(v is None or not str(v).strip() for v in row.values.values()):
                continue
            columns.update(dict.fromkeys(row.values))
            values.append(row.values)
            if len(values) >= limit:
                break
    except Exception:  # noqa: BLE001  the processing/preview parse reports the real error
        pass
    return list(columns), values
