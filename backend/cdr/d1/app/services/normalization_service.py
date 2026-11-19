"""Value normalization for contract fields and Developer 1's derived columns.

Text fields: surrounding whitespace trimmed; empty → NULL. Case, punctuation and number
formats (e.g. phone numbers) are NOT changed.

timestamp (ISO 8601 date and time, e.g. 2026-10-01T09:00:00 or 2026-10-01 09:00:00):
- `timestamp` keeps the wall-clock time exactly as written in the source (no zone).
- `timestamp_utc` is the UTC instant when a zone is known:
    * the value carries an offset (…+05:30 / …Z)      → tz source `source_offset`
    * otherwise the import's CONFIRMED IANA zone        → tz source `import_timezone`
    * no offset and no confirmed zone                   → NULL here (never guessed); file
      processing then fails with SOURCE_TIMEZONE_REQUIRED (OPEN-06, no server default)
- Local times that are ambiguous (DST fall-back) or do not exist (DST spring-forward)
  in the import timezone keep `timestamp_utc` NULL and raise a warning.
- Ambiguous formats such as 01/10/2026 are rejected rather than guessed.
The raw value always stays in `source_values`.

duration_seconds: non-negative whole number of seconds.

Call direction vs service type (never confused, never inferred):
- `call_direction` ∈ {incoming, outgoing} and `service_type` ∈ {voice, sms, data} are
  derived only from explicit tokens in the source value (see vocabularies below), e.g.
  "Outgoing" → direction outgoing, service type NULL; "SMS-MO" → sms + outgoing.
- A value with no recognised token leaves both NULL (warning); nothing is inferred from
  duration, numbers or other fields.
"""

import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TEXT_FIELDS = (
    "record_id", "a_party", "b_party", "call_type", "imei", "imsi",
    "tower_id", "lac", "operator", "network_type",
)
NORMALIZED_FIELDS = (*TEXT_FIELDS, "timestamp", "duration_seconds")
MAX_INTEGER = 2_147_483_647
_DIGITS = re.compile(r"\d+")

# Explicit vocabularies (case-insensitive tokens). Extend only with values a source
# actually documents; never add tokens that would imply something not stated.
DIRECTION_TOKENS = {
    "incoming": "incoming", "in": "incoming", "mt": "incoming", "terminating": "incoming",
    "terminated": "incoming", "inbound": "incoming", "received": "incoming",
    "outgoing": "outgoing", "out": "outgoing", "mo": "outgoing", "originating": "outgoing",
    "originated": "outgoing", "outbound": "outgoing", "dialled": "outgoing", "dialed": "outgoing",
}
SERVICE_TOKENS = {
    "voice": "voice",
    "sms": "sms",
    "data": "data", "gprs": "data", "internet": "data", "pdp": "data",
}
_TOKEN_SPLIT = re.compile(r"[\s\-_/.,;:()]+")


@dataclass(frozen=True)
class NormalizationIssue:
    code: str
    message: str
    severity: str = "error"


@dataclass(frozen=True)
class TimestampResult:
    local: datetime | None = None          # wall clock as written (naive)
    utc: datetime | None = None            # aware UTC instant, if a zone is known
    offset_minutes: int | None = None      # offset applied to get UTC
    tz_source: str | None = None           # "source_offset" | "import_timezone"
    issue: NormalizationIssue | None = None


def _clean(raw: str | None) -> str | None:
    if raw is None:
        return None
    text = raw.strip()
    return text or None


def load_timezone(name: str | None) -> ZoneInfo | None:
    """IANA zone or None; raises ValueError for unknown names."""
    if not name:
        return None
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"Unknown IANA timezone '{name}'.") from exc


def _minutes(delta: timedelta | None) -> int | None:
    return None if delta is None else int(delta.total_seconds() // 60)


DATE_ORDERS = ("DMY", "MDY")
# Operator formats (local wall clock, no offset): D/M/Y or M/D/Y with "/", "-" or ".";
# Y/M/D with "/" or "."; 24-hour time HH:MM[:SS] or 12-hour with AM/PM. Four-digit years only.
_DMY_LIKE = re.compile(r"^(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{4})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?$")
_YMD_SLASH = re.compile(r"^(\d{4})[/.](\d{1,2})[/.](\d{1,2})[ T](\d{1,2}):(\d{2})(?::(\d{2}))?\s*([AaPp][Mm])?$")
TIMESTAMP_FORMATS_HINT = ("Expected an ISO 8601 date and time (2026-10-01T09:00:00) or DD/MM/YYYY HH:MM[:SS] "
                          "/ MM/DD/YYYY HH:MM[:SS] with a 4-digit year.")


def _clock(hour: str, minute: str, second: str | None, meridiem: str | None) -> tuple[int, int, int]:
    h, m, s = int(hour), int(minute), int(second or 0)
    if meridiem:
        if not 1 <= h <= 12:
            raise ValueError("12-hour clock needs an hour from 1 to 12")
        h = h % 12 + (12 if meridiem.lower() == "pm" else 0)
    return h, m, s


def _parse_operator_format(text: str, date_order: str | None) -> datetime | NormalizationIssue | None:
    """datetime, an issue (invalid/ambiguous), or None when the text is not in these formats."""
    match = _YMD_SLASH.match(text)
    if match:
        y, mo, d, hh, mi, ss, ap = match.groups()
        try:
            return datetime(int(y), int(mo), int(d), *_clock(hh, mi, ss, ap))
        except ValueError:
            return NormalizationIssue("INVALID_TIMESTAMP", TIMESTAMP_FORMATS_HINT)
    match = _DMY_LIKE.match(text)
    if not match:
        return None
    first, second, y, hh, mi, ss, ap = match.groups()
    a, b = int(first), int(second)
    if date_order is None:
        if a > 12 >= b:
            date_order = "DMY"
        elif b > 12 >= a:
            date_order = "MDY"
        elif a == b:
            date_order = "DMY"  # same date either way
        else:
            return NormalizationIssue(
                "TIMESTAMP_AMBIGUOUS_DATE",
                f"'{text}' could be day/month or month/day; set the date order (DD/MM or MM/DD) for this import.")
    day, month = (a, b) if date_order == "DMY" else (b, a)
    try:
        return datetime(int(y), month, day, *_clock(hh, mi, ss, ap))
    except ValueError:
        return NormalizationIssue("INVALID_TIMESTAMP", TIMESTAMP_FORMATS_HINT)


def normalize_timestamp(raw: str | None, zone: ZoneInfo | None = None,
                        date_order: str | None = None) -> TimestampResult:
    text = _clean(raw)
    if text is None:
        return TimestampResult()
    try:
        value = datetime.fromisoformat(text) if len(text) >= 16 and text[4:5] == "-" else None
    except ValueError:
        value = None
    if value is None:
        parsed = _parse_operator_format(text, date_order)
        if isinstance(parsed, NormalizationIssue):
            return TimestampResult(issue=parsed)
        value = parsed
    if value is None:
        return TimestampResult(issue=NormalizationIssue("INVALID_TIMESTAMP", TIMESTAMP_FORMATS_HINT))

    if value.tzinfo is not None:
        return TimestampResult(local=value.replace(tzinfo=None), utc=value.astimezone(UTC),
                               offset_minutes=_minutes(value.utcoffset()), tz_source="source_offset")
    if zone is None:
        return TimestampResult(local=value)

    early, late = value.replace(tzinfo=zone, fold=0), value.replace(tzinfo=zone, fold=1)
    if early.utcoffset() != late.utcoffset():
        # Same wall clock maps to two instants (DST fall-back) or to none (spring-forward).
        roundtrip = early.astimezone(UTC).astimezone(zone).replace(tzinfo=None)
        code, what = (("TIMESTAMP_NONEXISTENT_LOCAL_TIME", "does not exist")
                      if roundtrip != value else ("TIMESTAMP_AMBIGUOUS_LOCAL_TIME", "is ambiguous"))
        return TimestampResult(local=value, issue=NormalizationIssue(
            code, f"Local time {what} in {zone.key} (daylight-saving change); UTC left empty.",
            severity="warning"))
    return TimestampResult(local=value, utc=early.astimezone(UTC),
                           offset_minutes=_minutes(early.utcoffset()), tz_source="import_timezone")


_MMSS = re.compile(r"(\d+):([0-5]\d)")
_HHMMSS = re.compile(r"(\d+):([0-5]\d):([0-5]\d)")
DURATION_FORMATS_HINT = ("Expected whole seconds, MM:SS or HH:MM:SS (e.g. 75, 01:15, 00:01:15); "
                         "minutes and seconds 00-59, no decimals or signs.")


def normalize_duration(raw: str | None) -> tuple[int | None, NormalizationIssue | None]:
    """Whole seconds, MM:SS (minutes may exceed 59) or HH:MM:SS → seconds. A two-part value is
    always MM:SS (never HH:MM). Anything else is rejected, never guessed."""
    text = _clean(raw)
    if text is None:
        return None, None
    if _DIGITS.fullmatch(text):
        seconds = int(text)
    elif (match := _HHMMSS.fullmatch(text)):
        seconds = int(match[1]) * 3600 + int(match[2]) * 60 + int(match[3])
    elif (match := _MMSS.fullmatch(text)):
        seconds = int(match[1]) * 60 + int(match[2])
    else:
        return None, NormalizationIssue("INVALID_DURATION", DURATION_FORMATS_HINT)
    if seconds > MAX_INTEGER:
        return None, NormalizationIssue("INVALID_DURATION", DURATION_FORMATS_HINT)
    return seconds, None


def _tokens(value: str) -> list[str]:
    return [t for t in _TOKEN_SPLIT.split(value.casefold()) if t]


def classify(value: str | None) -> tuple[str | None, str | None, bool]:
    """(direction, service_type, recognised) from explicit tokens only. Conflicting
    tokens of the same kind give None for that kind."""
    text = _clean(value)
    if text is None:
        return None, None, True
    tokens = _tokens(text)
    directions = {DIRECTION_TOKENS[t] for t in tokens if t in DIRECTION_TOKENS}
    services = {SERVICE_TOKENS[t] for t in tokens if t in SERVICE_TOKENS}
    recognised = bool(directions or services)
    direction = next(iter(directions)) if len(directions) == 1 else None
    service = next(iter(services)) if len(services) == 1 else None
    return direction, service, recognised


def normalize_text(raw: str | None) -> str | None:
    return _clean(raw)


# --- Identifier checks (3GPP TS 23.003). Warnings only: values are stored as given. ---

def _luhn_ok(digits: str) -> bool:
    total = 0
    for index, ch in enumerate(reversed(digits)):
        n = int(ch)
        if index % 2 == 1:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
    return total % 10 == 0


def check_imei(value: str | None) -> NormalizationIssue | None:
    """IMEI = 14 digits + Luhn check digit (15); IMEISV = 16 digits; 14 digits without
    the check digit are also valid (TS 23.003 §6.2, Annex B)."""
    if value is None:
        return None
    if not value.isdigit() or len(value) not in (14, 15, 16):
        return NormalizationIssue("IMEI_FORMAT",
                                  "Not a 14/15-digit IMEI or 16-digit IMEISV (3GPP TS 23.003).", "warning")
    if len(value) == 15 and not _luhn_ok(value):
        return NormalizationIssue("IMEI_CHECK_DIGIT", "IMEI check digit (Luhn) does not match.", "warning")
    return None


def check_imsi(value: str | None) -> NormalizationIssue | None:
    """IMSI = MCC (3) + MNC (2-3) + MSIN; digits only, at most 15 (TS 23.003 §2.2)."""
    if value is None:
        return None
    if not value.isdigit() or not 6 <= len(value) <= 15:
        return NormalizationIssue("IMSI_FORMAT", "Not a 6-15 digit IMSI (3GPP TS 23.003).", "warning")
    return None


def check_lac(value: str | None) -> NormalizationIssue | None:
    """LAC is a 2-octet code; 0000 and FFFE are reserved (TS 23.003 §4.1). Only decimal
    values are checked; other notations (e.g. hex) are kept as given, never converted."""
    if value is None:
        return None
    if not value.isdigit():
        return NormalizationIssue("LAC_FORMAT", "LAC is not a decimal number; kept as given.", "warning")
    number = int(value)
    if number > 0xFFFF:
        return NormalizationIssue("LAC_OUT_OF_RANGE", "LAC exceeds the 2-octet range (0-65535).", "warning")
    if number in (0x0000, 0xFFFE):
        return NormalizationIssue("LAC_RESERVED", "LAC 0 and 65534 (FFFE) are reserved values.", "warning")
    return None


# Radio access technology names (3GPP) → generation. Explicit tokens only.
NETWORK_TOKENS = {
    "2g": "2G", "gsm": "2G", "gprs": "2G", "edge": "2G", "geran": "2G",
    "3g": "3G", "umts": "3G", "wcdma": "3G", "utran": "3G", "hspa": "3G", "hspa+": "3G",
    "hsdpa": "3G", "hsupa": "3G",
    "4g": "4G", "lte": "4G", "eutran": "4G", "e-utran": "4G", "volte": "4G",
    "5g": "5G", "nr": "5G", "ngran": "5G",
}


def network_generation(value: str | None) -> tuple[str | None, bool]:
    """(generation, recognised). Conflicting tokens (e.g. "3G/4G") give None."""
    text = _clean(value)
    if text is None:
        return None, True
    found = {NETWORK_TOKENS[t] for t in re.split(r"[\s_/,;()]+", text.casefold()) if t in NETWORK_TOKENS}
    if not found and text.casefold() in NETWORK_TOKENS:
        found = {NETWORK_TOKENS[text.casefold()]}
    return (next(iter(found)) if len(found) == 1 else None), bool(found)


def normalize_field(field: str, raw: str | None) -> tuple[object, NormalizationIssue | None]:
    """Backward-compatible single-field normalization (timestamp without zone)."""
    if field == "timestamp":
        result = normalize_timestamp(raw)
        return result.local, result.issue
    if field == "duration_seconds":
        return normalize_duration(raw)
    if field in TEXT_FIELDS:
        return _clean(raw), None
    raise KeyError(field)
