"""India identity rules (SEC-D1): default checks, quality flags and display format for subscriber identifiers.

The module serves Indian operators. Subscriber numbers are stored in one form, **E.164 digits without the plus
sign** (``919876543210``). The database accepts any valid E.164 number, IMSI (14-15 digits) and IMEI (14-16 digits),
because real Indian operator data contains inbound roamers (foreign MSISDN / IMSI) and 13-digit M2M numbers. The
India rules below are the *default expectation*: a record that does not meet them is ingested and **flagged**, never
dropped. The flags are computed at query time by the SQL function ``ipdr_identity_flags`` (migration
0017_india), which mirrors :func:`identity_flags` exactly (``tests/test_india_rules.py`` checks both on the same
values), and counted per batch in the intake report.

Flags:

* ``non_indian_msisdn``: the number is not ``91`` + a 10-digit mobile number starting with 6-9, and not an M2M number;
* ``m2m_msisdn``: ``91`` + 13 digits (Indian machine-to-machine numbering);
* ``inbound_roamer``: the IMSI's MCC is not an Indian MCC (404 or 405);
* ``imei_luhn_fail``: a 15-digit IMEI whose check digit is wrong.
"""
from __future__ import annotations

import re

COUNTRY_CODE = "91"
INDIAN_MCCS = ("404", "405")
TIMEZONE = "Asia/Kolkata"                       # IST, UTC+05:30, no daylight saving
INDIAN_MOBILE_RE = re.compile(r"^91[6-9][0-9]{9}$")
INDIAN_M2M_RE = re.compile(r"^91[0-9]{13}$")
FLAGS = ("non_indian_msisdn", "m2m_msisdn", "inbound_roamer", "imei_luhn_fail")


def luhn_valid(number: str) -> bool:
    if not number.isdigit() or len(number) < 2:
        return False
    total = 0
    for i, ch in enumerate(reversed(number)):
        d = int(ch)
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


def msisdn_flags(msisdn: str | None) -> list[str]:
    if not msisdn:
        return []
    if INDIAN_MOBILE_RE.fullmatch(msisdn):
        return []
    if INDIAN_M2M_RE.fullmatch(msisdn):
        return ["m2m_msisdn"]
    return ["non_indian_msisdn"]


def identity_flags(msisdn: str | None, imsi: str | None, imei: str | None) -> list[str]:
    """Quality flags for one record's stored identifiers, in the fixed order of :data:`FLAGS`."""
    found = set(msisdn_flags(msisdn))
    if imsi and imsi[:3] not in INDIAN_MCCS:
        found.add("inbound_roamer")
    if imei and len(imei) == 15 and not luhn_valid(imei):
        found.add("imei_luhn_fail")
    return [f for f in FLAGS if f in found]


def row_flags(values: dict) -> list[str]:
    """Flags for a parsed row of any evidence table (flows and AAA sessions: ``msisdn``; CDRs: ``a_msisdn``)."""
    return identity_flags(values.get("msisdn", values.get("a_msisdn")), values.get("imsi"), values.get("imei"))


def display_msisdn(stored: str | None) -> str | None:
    """Stored digits → display form. ``919876543210`` → ``+91 98765 43210``; masked ``9198XXXXX210`` →
    ``+91 98XXX XX210``; M2M ``91`` + 13 → ``+91 <13 digits>``; foreign ``447700900123`` → ``+447700900123``.
    Values that are not E.164 digits (short codes, already formatted text) are returned unchanged."""
    if not stored or not re.fullmatch(r"[1-9][0-9X]{7,14}", stored):
        return stored
    if len(stored) == 12 and stored.startswith(COUNTRY_CODE):
        national = stored[2:]
        return f"+91 {national[:5]} {national[5:]}"
    if len(stored) == 15 and stored.startswith(COUNTRY_CODE):
        return f"+91 {stored[2:]}"
    return "+" + stored
