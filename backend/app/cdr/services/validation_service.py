"""Row validation: maps a parsed row, normalizes values and collects errors/warnings.

A row is rejected if it has any error; warnings are kept with the accepted record.
Errors:
- Parser row issues (column count mismatch, nested XML, Excel error cells, ...).
- NUL characters anywhere in the row (PostgreSQL text/JSONB cannot store them).
- Field normalization failures (see normalization_service).
- `case_id` present in the row but different from the import's case (#22).
- No contract field has a value.
- Date range, mode `exclude`: timestamp known and outside the range.
Warnings:
- Ambiguous / non-existent local times in the import timezone (UTC left empty).
- MSISDN_NOT_CANONICAL: a_party / b_party has no canonical `np-msisdn.v1` value (short code,
  landline, foreign or invalid); the original value is stored unchanged.
- Unrecognised call_type / service values, or conflicting service/direction sources.
- Date range, mode `flag`: timestamp outside the range (record kept, status out_of_range).
- Date range set but the row has no timestamp (status not_evaluated, never excluded).

Date range semantics: inclusive dates, compared with the DATE OF THE TIMESTAMP AS WRITTEN
in the source (local wall clock), independent of timezone conversion.
`import_id` and `source_file` values in the file are preserved in `source_values` only.

Source timezone (OPEN-06, approved 2026-11-10): the import's IANA zone is applied to
timestamps without an offset ONLY when the analyst confirmed it
(`source_timezone_confirmed`). There is no server-side default. Processing refuses a file
with a naive timestamp and no confirmed zone (import_service, SOURCE_TIMEZONE_REQUIRED).
"""

from dataclasses import dataclass, field
from datetime import date
from zoneinfo import ZoneInfo

from app.cdr.parsers.base_parser import ParsedRow
from app.cdr.services.duplicate_service import fingerprint
from app.cdr.services.mapping_service import FieldMapping
from app.cdr.services.msisdn_dispatch import DEFAULT_RULE_VERSION, canonical_for, require_supported
from app.cdr.services.normalization_service import (
    NORMALIZED_FIELDS,
    TEXT_FIELDS,
    check_imei,
    check_imsi,
    check_lac,
    classify,
    load_timezone,
    network_generation,
    normalize_duration,
    normalize_text,
    normalize_timestamp,
    DATE_ORDERS,
)

DATE_RANGE_MODES = ("flag", "exclude")


@dataclass(frozen=True)
class RowRules:
    """Per-processing normalization options (all optional)."""
    source_timezone: str | None = None
    # The analyst confirmed `source_timezone` for timestamps without an offset. An
    # unconfirmed zone is recorded but never applied (OPEN-06).
    source_timezone_confirmed: bool = False
    date_from: date | None = None
    date_to: date | None = None
    date_range_mode: str = "flag"
    required_fields: tuple[str, ...] = ()  # from REQUIRED_CDR_FIELDS
    date_order: str | None = None          # "DMY" | "MDY" for D/M/Y vs M/D/Y timestamps
    # MSISDN rule for NEW canonical values: np-msisdn.v1 (legacy Nepal, the default so nothing
    # changes) or in-msisdn.v1 (India). Set from CDR_ACTIVE_MSISDN_RULE by the import route.
    msisdn_rule_version: str = DEFAULT_RULE_VERSION

    def __post_init__(self) -> None:
        require_supported(self.msisdn_rule_version)  # raises ValueError if unknown
        load_timezone(self.source_timezone)  # raises ValueError if unknown
        if self.source_timezone_confirmed and not self.source_timezone:
            raise ValueError("source_timezone_confirmed requires a source_timezone.")
        if self.date_order not in (None, *DATE_ORDERS):
            raise ValueError("date_order must be 'DMY' or 'MDY'.")
        if self.date_range_mode not in DATE_RANGE_MODES:
            raise ValueError("date_range_mode must be 'flag' or 'exclude'.")
        if self.date_from and self.date_to and self.date_from > self.date_to:
            raise ValueError("date_from must not be after date_to.")

    @property
    def zone(self) -> ZoneInfo | None:
        """The zone applied to naive timestamps: only a CONFIRMED zone, never a default."""
        return load_timezone(self.source_timezone) if self.source_timezone_confirmed else None

    @property
    def has_date_range(self) -> bool:
        return self.date_from is not None or self.date_to is not None

    def as_dict(self) -> dict[str, str | None]:
        return {
            "source_timezone": self.source_timezone,
            "source_timezone_confirmed": self.source_timezone_confirmed,
            "date_from": self.date_from.isoformat() if self.date_from else None,
            "date_to": self.date_to.isoformat() if self.date_to else None,
            "date_range_mode": self.date_range_mode if self.has_date_range else None,
            "date_range_basis": "date of the timestamp as written in the source, inclusive",
            "date_order": self.date_order,
        }


@dataclass(frozen=True)
class FieldError:
    code: str
    message: str
    field_name: str | None = None
    source_column: str | None = None
    source_value: str | None = None


@dataclass
class RowResult:
    row: ParsedRow
    normalized: dict[str, object] = field(default_factory=dict)
    errors: list[FieldError] = field(default_factory=list)
    warnings: list[FieldError] = field(default_factory=list)
    unmapped_columns: set[str] = field(default_factory=set)
    mapped_fields: set[str] = field(default_factory=set)
    fingerprint: str | None = None

    @property
    def accepted(self) -> bool:
        return not self.errors


def _derive_call_classification(result: RowResult, resolved: dict[str, str],
                                values: dict[str, str | None]) -> None:
    call_type_column = resolved.get("call_type")
    call_type_raw = values.get(call_type_column) if call_type_column else None
    direction, service, recognised = classify(call_type_raw)
    if call_type_raw and call_type_raw.strip() and not recognised:
        result.warnings.append(FieldError(
            "UNRECOGNIZED_CALL_TYPE",
            "call_type has no recognised direction or service token; both left empty.",
            "call_type", call_type_column, call_type_raw))

    derived = {"call_direction": direction, "service_type": service}
    for target in ("call_direction", "service_type"):
        column = resolved.get(target)
        raw = values.get(column) if column is not None else None
        if not (raw and raw.strip()):
            continue
        found_direction, found_service, _ = classify(raw)
        dedicated = found_direction if target == "call_direction" else found_service
        label = target.replace("_", " ")
        if dedicated is None:
            # Unrecognised dedicated value: keep what call_type stated (if anything).
            result.warnings.append(FieldError(
                f"UNRECOGNIZED_{target.upper()}", f"Value not recognised as a {label}.",
                target, column, raw))
        elif derived[target] is not None and derived[target] != dedicated:
            result.warnings.append(FieldError(
                f"CONFLICTING_{target.upper()}",
                f"The {label} in its own column differs from call_type; left empty.",
                target, column, raw))
            derived[target] = None
        else:
            derived[target] = dedicated

    result.normalized["call_direction"] = derived["call_direction"]
    result.normalized["service_type"] = derived["service_type"]


def validate_row(row: ParsedRow, mapping: FieldMapping, case_id: str,
                 rules: RowRules | None = None) -> RowResult:
    rules = rules or RowRules()
    result = RowResult(row=row)
    resolved, result.unmapped_columns = mapping.resolve(list(row.values))
    result.mapped_fields = set(resolved)
    values = row.values

    for issue in row.issues:
        result.errors.append(FieldError(issue.code, issue.message, None,
                                        issue.source_column, issue.source_value))
    for column, value in values.items():
        if "\x00" in column or (value is not None and "\x00" in value):
            result.errors.append(FieldError("INVALID_CHARACTER", "Value contains a NUL character.",
                                            None, column, value))

    def raw_of(target: str) -> tuple[str | None, str | None]:
        column = resolved.get(target)
        return column, (values.get(column) if column is not None else None)

    for name in TEXT_FIELDS:
        result.normalized[name] = normalize_text(raw_of(name)[1])

    # Canonical MSISDN under the configured rule (np-msisdn.v1 legacy Nepal by default,
    # in-msisdn.v1 India): derived only; a_party / b_party stay as given.
    msisdn_rule = rules.msisdn_rule_version
    any_party = False
    for name in ("a_party", "b_party"):
        stored = result.normalized[name]
        if stored is None:
            result.normalized[f"{name}_canonical"] = None
            continue
        any_party = True
        msisdn = canonical_for(msisdn_rule, stored)
        result.normalized[f"{name}_canonical"] = msisdn.canonical
        if msisdn.canonical is None:
            column, raw = raw_of(name)
            result.warnings.append(FieldError(
                "MSISDN_NOT_CANONICAL",
                f"No canonical {msisdn_rule} value ({msisdn.reason.value}); "
                "the original value is stored unchanged.",
                name, column, raw))
    result.normalized["msisdn_rule_version"] = msisdn_rule if any_party else None

    # Identifier format checks (3GPP TS 23.003): warnings; stored values are unchanged.
    for name, check in (("imei", check_imei), ("imsi", check_imsi), ("lac", check_lac)):
        issue = check(result.normalized[name])
        if issue:
            column, raw = raw_of(name)
            result.warnings.append(FieldError(issue.code, issue.message, name, column, raw))
    generation, recognised = network_generation(result.normalized["network_type"])
    result.normalized["network_generation"] = generation
    if result.normalized["network_type"] and generation is None:
        column, raw = raw_of("network_type")
        result.warnings.append(FieldError(
            "UNRECOGNIZED_NETWORK_TYPE" if not recognised else "AMBIGUOUS_NETWORK_TYPE",
            "network_type has no single recognised technology; generation left empty.",
            "network_type", column, raw))

    column, raw = raw_of("duration_seconds")
    result.normalized["duration_seconds"], issue = normalize_duration(raw)
    if issue:
        result.errors.append(FieldError(issue.code, issue.message, "duration_seconds", column, raw))

    column, raw = raw_of("timestamp")
    ts = normalize_timestamp(raw, rules.zone, rules.date_order)
    result.normalized.update({
        "timestamp": ts.local, "timestamp_utc": ts.utc,
        "timestamp_utc_offset_minutes": ts.offset_minutes, "timestamp_tz_source": ts.tz_source,
        # The confirmed IANA zone actually used for this value (NULL for source offsets).
        "timestamp_timezone": rules.source_timezone if ts.tz_source == "import_timezone" else None,
    })
    if ts.issue:
        target = result.errors if ts.issue.severity == "error" else result.warnings
        target.append(FieldError(ts.issue.code, ts.issue.message, "timestamp", column, raw))

    case_column, raw_case = raw_of("case_id")
    if raw_case is not None and raw_case.strip() and raw_case.strip() != case_id:
        result.errors.append(FieldError(
            "CASE_ID_MISMATCH", "case_id in the file differs from the import's case.",
            "case_id", case_column, raw_case))

    _derive_call_classification(result, resolved, values)

    result.normalized["date_range_status"] = None
    if rules.has_date_range:
        local = ts.local
        if local is None:
            result.normalized["date_range_status"] = "not_evaluated"
            if not ts.issue:
                result.warnings.append(FieldError(
                    "DATE_RANGE_NOT_EVALUATED", "No timestamp; the row is kept regardless of the date range.",
                    "timestamp", column, raw))
        else:
            day = local.date()
            outside = ((rules.date_from and day < rules.date_from)
                       or (rules.date_to and day > rules.date_to))
            result.normalized["date_range_status"] = "out_of_range" if outside else "in_range"
            if outside:
                message = (f"Timestamp date {day.isoformat()} is outside the selected range "
                           f"{rules.date_from or '…'} to {rules.date_to or '…'}.")
                if rules.date_range_mode == "exclude":
                    result.errors.append(FieldError("TIMESTAMP_OUT_OF_RANGE", message + " Row excluded.",
                                                    "timestamp", column, raw))
                else:
                    result.warnings.append(FieldError("TIMESTAMP_OUT_OF_RANGE", message + " Record kept.",
                                                      "timestamp", column, raw))

    for name in rules.required_fields:
        if result.normalized.get(name) is None and not any(e.field_name == name for e in result.errors):
            column, raw = raw_of(name)
            result.errors.append(FieldError(
                "MISSING_REQUIRED_FIELD",
                f"Required field '{name}' is " + ("not mapped." if column is None else "empty."),
                name, column, raw))

    if not result.errors and all(result.normalized[f] is None for f in NORMALIZED_FIELDS):
        result.errors.append(FieldError("NO_MAPPED_VALUES", "No contract field has a value."))

    if result.accepted:
        result.fingerprint = fingerprint(result.normalized)
    return result
