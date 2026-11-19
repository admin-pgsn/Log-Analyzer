"""Country-neutral names for the MSISDN rule registry and the default time zone (Phase 1).

Spec: `d3-location-investigation/integration/IN_MSISDN_V1_SPEC.md`, section "Configuration
names". The same names and values exist in D1 (`app/services/country_profile.py`) and D2
(`app/utils/country_profile.py`); the shared test data checks they agree.

PHASE 2B: `d1_mapping.py` consults this registry. It accepts `c01.v1` rows whose
`msisdn_rule_version` is any registered rule and checks each canonical phone value against the
pattern of its OWN row's rule. `np-msisdn.v1` is LEGACY (stored Nepal rows stay valid and are
never relabelled); `in-msisdn.v1` is the current India rule. D3 never derives canonical numbers.
The timezone and rule-name constants are not read by any D3 behaviour yet.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Environment variable names (new, country-neutral). Not read anywhere in Phase 1.
ENV_ACTIVE_MSISDN_RULE = "CDR_ACTIVE_MSISDN_RULE"
ENV_DEFAULT_SOURCE_TIMEZONE = "CDR_DEFAULT_SOURCE_TIMEZONE"
ENV_DEFAULT_DISPLAY_TIMEZONE = "CDR_DEFAULT_DISPLAY_TIMEZONE"  # D2 keeps DISPLAY_TIMEZONE too

CURRENT_MSISDN_RULE_VERSION = "in-msisdn.v1"
DEFAULT_SOURCE_TIMEZONE = "Asia/Kolkata"
DEFAULT_DISPLAY_TIMEZONE = "Asia/Kolkata"
TIMEZONE_LABEL = "IST"
UTC_OFFSET = "+05:30"

STATUS_CURRENT = "current"
STATUS_LEGACY = "legacy"


@dataclass(frozen=True)
class MsisdnRuleInfo:
    version: str
    status: str  # "current" | "legacy"
    country_iso: str
    country_code: str
    canonical_pattern: str  # full-match regex of a canonical value
    canonical_length: int

    def is_canonical(self, value: str | None) -> bool:
        return value is not None and re.fullmatch(self.canonical_pattern, value) is not None


# Supported-rule registry. Rows keep the rule version they were canonicalised under.
MSISDN_RULES: dict[str, MsisdnRuleInfo] = {
    "in-msisdn.v1": MsisdnRuleInfo(
        "in-msisdn.v1", STATUS_CURRENT, "IN", "91", r"91[6-9][0-9]{9}", 12
    ),
    "np-msisdn.v1": MsisdnRuleInfo(
        "np-msisdn.v1", STATUS_LEGACY, "NP", "977", r"9779[0-9]{9}", 13
    ),
}


def is_supported_rule(version: str | None) -> bool:
    return version in MSISDN_RULES


def rule_info(version: str) -> MsisdnRuleInfo:
    """Registry entry for `version`; raises KeyError for an unknown rule version."""
    return MSISDN_RULES[version]


def is_canonical_for_rule(version: str | None, value: str | None) -> bool:
    """True when `value` is canonical under the (supported) rule `version`."""
    return version in MSISDN_RULES and MSISDN_RULES[version].is_canonical(value)
