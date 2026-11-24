"""India MSISDN canonicalisation, rule `in-msisdn.v1` (approved scope decision, Phase 1).

Identical to Developer 1's `app/services/in_msisdn_rule.py`.
Spec: `d3-location-investigation/integration/IN_MSISDN_V1_SPEC.md`. Shared test cases:
`tests_unit/data/in_msisdn_v1_cases.json` (identical copies in D1, D2 and D3).

This is the DEFAULT rule. It is applied through `msisdn_dispatch` to new imports and to the numbers typed in
search and analytics (`CdrFilters.msisdn_rule`, else the active rule). The Nepal rule `np-msisdn.v1` is legacy: it
applies only when chosen explicitly, and rows stored under it keep it.

The original value is never changed. This module only DERIVES a canonical value:

* canonical values are digits only: `91` + a 10-digit mobile number starting 6, 7, 8 or 9
  (12 digits, E.164 without `+`);
* a 10-digit mobile number                       ->  `91` + the number;
* an 11-digit value `0` + 10-digit mobile        ->  `91` + the mobile number;
* `+91…` / `0091…` / `91…` followed by a 10-digit mobile number  ->  `91` + that number;
* everything else gets NO canonical value, with a fixed reason: landlines (including
  `+91` / `91` + STD code + number), short codes and service numbers (100, 112, 1800…, 1860…,
  140…), foreign numbers (any other `+` / `00` country code, including `+977`), empty or
  otherwise invalid values.

Formatting characters (space, hyphen, dot, parentheses) are removed before the checks; any
other character (including non-ASCII digits) makes the value invalid. Nothing is guessed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

RULE_VERSION = "in-msisdn.v1"
COUNTRY_CODE = "91"
MOBILE_DIGITS = 10  # national significant number of an Indian mobile, starting 6-9
SHORT_CODE_MAX_DIGITS = 6

_FORMATTING = re.compile(r"[\s\-.()]")
_MOBILE = re.compile(r"[6-9]\d{9}")
_TRUNK_MOBILE = re.compile(r"0[6-9]\d{9}")
_CANONICAL = re.compile(r"91[6-9]\d{9}")
_NATIONAL_LANDLINE = re.compile(r"[1-5]\d{9}")  # STD code + subscriber number, 10 digits
# Toll-free 1800 / 1860 and telemarketer 140 service numbers (reported as short_code).
_SERVICE_NUMBER = re.compile(r"1(?:800|860)\d{6,7}|140\d{7}")


class MsisdnReason(str, Enum):
    """Why a value has no canonical form (fixed set; never the value itself).

    Same values as the Nepal rule's reasons; the set is shared by all rule versions."""

    EMPTY = "empty"
    INVALID_CHARACTERS = "invalid_characters"
    SHORT_CODE = "short_code"
    LANDLINE = "landline"
    FOREIGN = "foreign"
    INVALID = "invalid"


@dataclass(frozen=True)
class MsisdnResult:
    canonical: str | None
    reason: MsisdnReason | None  # None when a canonical value was derived
    rule_version: str = RULE_VERSION


def is_canonical(value: str | None) -> bool:
    """True when `value` is a canonical `in-msisdn.v1` value (91 + 10-digit mobile)."""
    return value is not None and _CANONICAL.fullmatch(value) is not None


def _ok(canonical: str) -> MsisdnResult:
    return MsisdnResult(canonical, None)


def _none(reason: MsisdnReason) -> MsisdnResult:
    return MsisdnResult(None, reason)


def canonical_msisdn(raw: str | None) -> MsisdnResult:
    """Derive the canonical value of one phone number under `in-msisdn.v1`."""
    if raw is None or not raw.strip():
        return _none(MsisdnReason.EMPTY)
    text = _FORMATTING.sub("", raw.strip())
    international = False
    if text.startswith("+"):
        text, international = text[1:], True
    elif text.startswith("00"):
        text, international = text[2:], True
    if not text or not text.isascii() or not text.isdigit():
        return _none(MsisdnReason.INVALID_CHARACTERS)

    if international or (text.startswith(COUNTRY_CODE) and len(text) > MOBILE_DIGITS):
        if not text.startswith(COUNTRY_CODE):
            return _none(MsisdnReason.FOREIGN)
        national = text[len(COUNTRY_CODE):]
        if _MOBILE.fullmatch(national):
            return _ok(COUNTRY_CODE + national)
        if _NATIONAL_LANDLINE.fullmatch(national):
            return _none(MsisdnReason.LANDLINE)  # 91 + STD code + subscriber number
        return _none(MsisdnReason.INVALID)

    if _MOBILE.fullmatch(text):
        return _ok(COUNTRY_CODE + text)
    if _TRUNK_MOBILE.fullmatch(text):
        return _ok(COUNTRY_CODE + text[1:])
    if text.startswith("0"):
        return _none(MsisdnReason.LANDLINE)  # trunk prefix 0 + STD code + number
    if len(text) <= SHORT_CODE_MAX_DIGITS or _SERVICE_NUMBER.fullmatch(text):
        return _none(MsisdnReason.SHORT_CODE)
    if _NATIONAL_LANDLINE.fullmatch(text):
        return _none(MsisdnReason.LANDLINE)  # STD code + number written without the trunk 0
    return _none(MsisdnReason.INVALID)
