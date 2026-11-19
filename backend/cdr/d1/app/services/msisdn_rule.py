"""Nepal MSISDN canonicalisation, rule `np-msisdn.v1` (OPEN-02, approved 2026-11-10).

The original value is never changed: `a_party` / `b_party` keep the trimmed source value and
`source_values` keeps it byte for byte. This module only DERIVES a canonical value:

* canonical values are digits only and start with `977` (E.164 without `+`);
* a 10-digit mobile number beginning with `9`  ->  `977` + the number;
* an 11-digit value beginning with `09`        ->  `9779` + the remaining 9 digits;
* `+977…` / `00977…` / `977…` followed by a 10-digit mobile number beginning with `9`
  ->  `977` + that number (only the international prefix is removed);
* everything else gets NO canonical value, with a fixed reason:
  short codes, landlines, foreign numbers, empty or otherwise invalid values.

Formatting characters (space, hyphen, dot, parentheses) are removed before the checks;
any other character makes the value invalid. Nothing is guessed: a value that does not
match one of the rules above stays without a canonical value.

The same function must be used for search input (Developer 2/3 searches, later batches),
so stored values and search terms are compared under the same rule version.

Note on `09…`: only 11-digit values qualify. Nepal landline numbers in the far-west
(area codes 091, 093–099) are written `09x-xxxxxx` (9 digits) and stay non-canonical
(reason `landline`).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

RULE_VERSION = "np-msisdn.v1"
COUNTRY_CODE = "977"
MOBILE_DIGITS = 10  # national significant number of a Nepal mobile, starting with 9
SHORT_CODE_MAX_DIGITS = 6

_FORMATTING = re.compile(r"[\s\-.()]")
_MOBILE = re.compile(r"9\d{9}")
_CANONICAL = re.compile(r"9779\d{9}")


class MsisdnReason(str, Enum):
    """Why a value has no canonical form (fixed set; never the value itself)."""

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
    """True when `value` is a canonical `np-msisdn.v1` value (977 + 10-digit mobile)."""
    return value is not None and _CANONICAL.fullmatch(value) is not None


def _ok(canonical: str) -> MsisdnResult:
    return MsisdnResult(canonical, None)


def _none(reason: MsisdnReason) -> MsisdnResult:
    return MsisdnResult(None, reason)


def canonical_msisdn(raw: str | None) -> MsisdnResult:
    """Derive the canonical value of one phone number under `np-msisdn.v1`."""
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
        if national and national[0] in "12345678":
            return _none(MsisdnReason.LANDLINE)  # 977 + area code + subscriber number
        return _none(MsisdnReason.INVALID)

    if _MOBILE.fullmatch(text):
        return _ok(COUNTRY_CODE + text)
    if len(text) == MOBILE_DIGITS + 1 and text.startswith("09"):
        return _ok(COUNTRY_CODE + "9" + text[2:])
    if text.startswith("0"):
        return _none(MsisdnReason.LANDLINE)  # trunk prefix 0 + area code + number
    if len(text) <= SHORT_CODE_MAX_DIGITS:
        return _none(MsisdnReason.SHORT_CODE)
    return _none(MsisdnReason.INVALID)
