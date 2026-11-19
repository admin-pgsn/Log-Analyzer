"""Normalisation of identifiers, addresses, protocols and timestamps (ARCHITECTURE §5.3).

Every function either returns the canonical value or raises ``NormalizationError`` with a stable
reason code, which the parsers record in ``ingest_rejects.reason_code``. The rules mirror the
database CHECK constraints (SEC-02), so a value that passes here cannot abort a COPY.
"""
from __future__ import annotations

import ipaddress
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from app.ipdr.ingest import identity

DEFAULT_COUNTRY_CODE = identity.COUNTRY_CODE   # India
E164_DIGITS_RE = re.compile(r"^[1-9][0-9]{7,14}$")
B_NUMBER_RE = re.compile(r"^\+?[0-9]{2,20}$")
IMSI_RE = re.compile(r"^[0-9]{14,15}$")
PROTOCOLS = {"ICMP": 1, "TCP": 6, "UDP": 17, "GRE": 47, "ESP": 50, "ICMPV6": 58, "SCTP": 132}


class NormalizationError(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


# ------------------------------------------------------------------ subscriber identifiers
def msisdn_e164(raw: str, country_code: str = DEFAULT_COUNTRY_CODE, national_len: int = 10) -> str:
    """Normalise an MSISDN to the stored form: E.164 digits **without** the plus sign.

    Indian forms (default country code 91) all give ``919876543210``: ``+919876543210``, ``00919876543210``,
    ``919876543210``, ``09876543210`` and the national ``9876543210`` (first digit 6-9). An Indian M2M number
    (13 digits nationally) gives ``91`` + 13 digits. A number with ``+`` or ``00`` is international (inbound
    roamers keep their own country code). An 11-15 digit number without a prefix that matches none of the Indian
    forms is taken as international without its plus sign (common in RADIUS ``Calling-Station-Id``). Separators
    (space, ``-``, ``.``, parentheses) are removed first. Numbers that are valid but not Indian mobile numbers are
    accepted and flagged later (``app.ingest.identity``), never rejected.
    """
    value = re.sub(r"[\s\-.()]", "", raw or "")
    if not value:
        raise NormalizationError("invalid_msisdn", "empty")
    if value.startswith("00"):
        value = "+" + value[2:]
    cc = country_code
    if value.startswith("+"):
        candidate = value[1:]
    elif not value.isdigit():
        raise NormalizationError("invalid_msisdn", f"unrecognised number format {raw!r}")
    elif len(value) == national_len and value[0] in "6789":
        candidate = cc + value
    elif len(value) == national_len + 1 and value[0] == "0" and value[1] in "6789":
        candidate = cc + value[1:]
    elif len(value) == len(cc) + national_len and value.startswith(cc):
        candidate = value
    elif len(value) == 13 and value[0] != "0":                  # Indian M2M number, national form
        candidate = cc + value
    elif len(value) == len(cc) + 13 and value.startswith(cc):   # Indian M2M number with country code
        candidate = value
    elif 11 <= len(value) <= 15 and value[0] != "0":
        candidate = value                                        # international without the plus sign
    else:
        raise NormalizationError("invalid_msisdn", f"unrecognised number format {raw!r}")
    if not E164_DIGITS_RE.fullmatch(candidate):
        raise NormalizationError("invalid_msisdn", f"not E.164 after normalisation: {raw!r}")
    return candidate


def b_number(raw: str, country_code: str = DEFAULT_COUNTRY_CODE) -> str:
    """Other party of a CDR: stored E.164 digits when it is a recognisable subscriber number, else digits as given
    (short codes, service numbers)."""
    try:
        return msisdn_e164(raw, country_code)
    except NormalizationError:
        value = re.sub(r"[\s\-.()]", "", raw or "")
        if not B_NUMBER_RE.fullmatch(value):
            raise NormalizationError("invalid_b_number", f"{raw!r}") from None
        return value


luhn_valid = identity.luhn_valid


def luhn_digit(body: str) -> str:
    for d in "0123456789":
        if luhn_valid(body + d):
            return d
    raise NormalizationError("invalid_imei", f"cannot compute check digit for {body!r}")


def imei(raw: str) -> str:
    """IMEI of 14-16 digits. A 15-digit IMEI with a wrong Luhn check digit is accepted and flagged
    (``imei_luhn_fail``, ``app.ingest.identity``), so the record is not lost."""
    value = (raw or "").strip()
    if not (14 <= len(value) <= 16 and value.isdigit()):
        raise NormalizationError("invalid_imei", f"IMEI must be 14-16 digits: {raw!r}")
    return value


def imei_from_imeisv(raw: str) -> tuple[str, str]:
    """IMEISV (16 digits, no check digit) → (IMEI with computed Luhn digit, IMEISV)."""
    value = (raw or "").strip()
    if not (len(value) == 16 and value.isdigit()):
        raise NormalizationError("invalid_imeisv", f"IMEISV must be 16 digits: {raw!r}")
    return value[:14] + luhn_digit(value[:14]), value


def imsi(raw: str) -> str:
    value = (raw or "").strip()
    if not IMSI_RE.fullmatch(value):
        raise NormalizationError("invalid_imsi", f"IMSI must be 14-15 digits: {raw!r}")
    return value


# ------------------------------------------------------------------ network fields
def ip(raw: str, field: str = "ip") -> str:
    try:
        return str(ipaddress.ip_address((raw or "").strip()))
    except ValueError:
        raise NormalizationError("invalid_ip", f"{field}: {raw!r}") from None


def port(raw: str, field: str = "port", optional: bool = False) -> int | None:
    value = (raw or "").strip()
    if value == "" and optional:
        return None
    if not value.isdigit() or not 0 <= int(value) <= 65535:
        raise NormalizationError("invalid_port", f"{field}: {raw!r}")
    return int(value)


def protocol(raw: str) -> int:
    value = (raw or "").strip().upper()
    if value.isdigit() and 0 <= int(value) <= 255:
        return int(value)
    if value in PROTOCOLS:
        return PROTOCOLS[value]
    raise NormalizationError("invalid_protocol", f"{raw!r}")


BIGINT_MAX = 2**63 - 1
INT_MAX = 2**31 - 1


def counter(raw: str, field: str, max_value: int = BIGINT_MAX, code: str = "invalid_counter") -> int:
    """Non-negative integer that fits its database column (bigint by default)."""
    value = (raw or "").strip()
    if not value.isdigit() or int(value) > max_value:
        raise NormalizationError(code, f"{field}: {raw!r}")
    return int(value)


# ------------------------------------------------------------------ time
def zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        raise NormalizationError("invalid_timezone", f"{name!r}") from None


def ts_iso(raw: str) -> datetime:
    """ISO 8601 with an explicit offset (or ``Z``) → aware UTC datetime. Naive values are rejected."""
    value = (raw or "").strip()
    try:
        dt = datetime.fromisoformat(value.replace("Z", "+00:00") if value.endswith("Z") else value)
    except ValueError:
        raise NormalizationError("invalid_timestamp", f"{raw!r}") from None
    if dt.tzinfo is None:
        raise NormalizationError("invalid_timestamp", f"no UTC offset: {raw!r}")
    return dt.astimezone(timezone.utc)


def ts_local(raw: str, fmt: str, tz: ZoneInfo) -> datetime:
    """Zone-less local timestamp in the operator's time zone → aware UTC datetime."""
    try:
        naive = datetime.strptime((raw or "").strip(), fmt)
    except ValueError:
        raise NormalizationError("invalid_timestamp", f"{raw!r} (expected {fmt})") from None
    return naive.replace(tzinfo=tz).astimezone(timezone.utc)


def ts_epoch(raw: str) -> datetime:
    value = (raw or "").strip()
    if not value.isdigit():
        raise NormalizationError("invalid_timestamp", f"epoch seconds expected: {raw!r}")
    try:
        return datetime(1970, 1, 1, tzinfo=timezone.utc) + timedelta(seconds=int(value))
    except OverflowError:
        raise NormalizationError("invalid_timestamp", f"epoch seconds out of range: {raw!r}") from None
