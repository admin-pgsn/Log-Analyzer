"""Nepal phone-number canonicalisation, shared rule ``np-msisdn.v1`` (OPEN-02).

Identical to Developer 1's rule (``app/services/msisdn_rule.py`` in the D1 module) and to
the SQL function ``np_msisdn_v1`` in ``database/migrations/003_np_msisdn_v1.sql``. The
shared test cases in ``tests_unit/data/np_msisdn_v1_cases.json`` check all three agree.

* Canonical values are digits only and start with ``977`` (E.164 without ``+``).
* A 10-digit mobile number beginning with ``9``     -> ``977`` + the number.
* An 11-digit value beginning with ``09``           -> ``9779`` + the remaining 9 digits.
* ``+977`` / ``00977`` / ``977`` + 10-digit mobile  -> ``977`` + that mobile number.
* Short codes, landlines (including 9-digit far-west ``09x`` numbers), foreign numbers and
  invalid values get NO canonical value. Identity is never inferred from them.

The original value is never changed: ``a_party`` / ``b_party`` stay as recorded and are
what the UI displays. The old India rule (``+91`` / leading ``0`` -> last 10 digits) is
removed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum

RULE_VERSION = "np-msisdn.v1"
COUNTRY_CODE = "977"
MOBILE_DIGITS = 10
SHORT_CODE_MAX_DIGITS = 6

_FORMATTING = re.compile(r"[\s\-.()]")
_MOBILE = re.compile(r"9\d{9}")
_CANONICAL = re.compile(r"9779\d{9}")
_NON_DIGIT = re.compile(r"\D")


class MsisdnReason(StrEnum):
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


class NonCanonicalNumber(ValueError):
    """A number given for identity-based analysis has no canonical value (-> HTTP 422)."""

    def __init__(self, label: str, reason: MsisdnReason) -> None:
        self.reason = reason
        super().__init__(
            f"{label} has no canonical {RULE_VERSION} number ({reason.value}). Identity-based "
            "analysis needs a Nepal mobile number such as 98XXXXXXXX or 9779XXXXXXXXX."
        )


def is_canonical(value: str | None) -> bool:
    return value is not None and _CANONICAL.fullmatch(value) is not None


def canonical_msisdn(raw: str | None) -> MsisdnResult:
    """Derive the canonical value of one phone number under ``np-msisdn.v1``."""
    if raw is None or not raw.strip():
        return MsisdnResult(None, MsisdnReason.EMPTY)
    text = _FORMATTING.sub("", raw.strip())
    international = False
    if text.startswith("+"):
        text, international = text[1:], True
    elif text.startswith("00"):
        text, international = text[2:], True
    if not text or not text.isascii() or not text.isdigit():
        return MsisdnResult(None, MsisdnReason.INVALID_CHARACTERS)

    if international or (text.startswith(COUNTRY_CODE) and len(text) > MOBILE_DIGITS):
        if not text.startswith(COUNTRY_CODE):
            return MsisdnResult(None, MsisdnReason.FOREIGN)
        national = text[len(COUNTRY_CODE):]
        if _MOBILE.fullmatch(national):
            return MsisdnResult(COUNTRY_CODE + national, None)
        if national and national[0] in "12345678":
            return MsisdnResult(None, MsisdnReason.LANDLINE)
        return MsisdnResult(None, MsisdnReason.INVALID)

    if _MOBILE.fullmatch(text):
        return MsisdnResult(COUNTRY_CODE + text, None)
    if len(text) == MOBILE_DIGITS + 1 and text.startswith("09"):
        return MsisdnResult(COUNTRY_CODE + "9" + text[2:], None)
    if text.startswith("0"):
        return MsisdnResult(None, MsisdnReason.LANDLINE)
    if len(text) <= SHORT_CODE_MAX_DIGITS:
        return MsisdnResult(None, MsisdnReason.SHORT_CODE)
    return MsisdnResult(None, MsisdnReason.INVALID)


def canonical_number(value: str | None) -> str | None:
    """Canonical ``np-msisdn.v1`` value, or None (never a guess)."""
    return canonical_msisdn(value).canonical


def require_canonical(value: str, label: str = "The number") -> str:
    """Canonical value for identity-based analysis; raises ``NonCanonicalNumber`` otherwise.

    Analyses keyed on a subscriber (focus number, common contacts, links, devices,
    anomalies) must never fall back to the whole case or to a guessed identity."""
    result = canonical_msisdn(value)
    if result.canonical is None:
        raise NonCanonicalNumber(label, result.reason or MsisdnReason.INVALID)
    return result.canonical


def partial_number_pattern(value: str) -> str:
    """LIKE pattern for partial matching on the CANONICAL columns.

    Only the digits typed are used. An international prefix (``+`` / ``00``) or a single
    trunk ``0`` is dropped, because canonical values never contain them: "98765 43",
    "098765" and "+97798765" all match ``9779876543210``.
    """
    digits = _NON_DIGIT.sub("", value.strip().removeprefix("+"))
    if digits.startswith("00"):
        digits = digits[2:]
    elif digits.startswith("0"):
        digits = digits[1:]
    if not digits:
        raise ValueError("A partial number search needs at least one digit.")
    return f"%{digits}%"
