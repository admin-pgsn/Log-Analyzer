"""Country-neutral names for the MSISDN rule registry and the default time zone (Phase 1).

Spec: `d3-location-investigation/integration/IN_MSISDN_V1_SPEC.md`, section "Configuration
names". The same names and values exist in D1 (`app/services/country_profile.py`) and D3
(`app/integrations/country_profile.py`); the shared test data checks they agree.

PHASE 2C: D2 reads this module. `app/config.py` takes the active MSISDN rule and the display
time zone from it, `app/utils/msisdn.py` dispatches search input to the rule, and the display
time zone label (NPT / IST) comes from `timezone_label`. `np-msisdn.v1` is LEGACY: its stored
rows stay valid and untouched. D2 keeps its existing `DISPLAY_TIMEZONE` setting, which wins over
the country-neutral names below.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

# Environment variable names (country-neutral). Read by app/config.py.
ENV_ACTIVE_MSISDN_RULE = "CDR_ACTIVE_MSISDN_RULE"
ENV_DEFAULT_SOURCE_TIMEZONE = "CDR_DEFAULT_SOURCE_TIMEZONE"
ENV_DEFAULT_DISPLAY_TIMEZONE = "CDR_DEFAULT_DISPLAY_TIMEZONE"  # D2 keeps DISPLAY_TIMEZONE too

CURRENT_MSISDN_RULE_VERSION = "in-msisdn.v1"
DEFAULT_SOURCE_TIMEZONE = "Asia/Kolkata"
DEFAULT_DISPLAY_TIMEZONE = "Asia/Kolkata"
TIMEZONE_LABEL = "IST"
UTC_OFFSET = "+05:30"

# Display zones D2 accepts for the supported countries (display only; stored instants are UTC).
# `label` is shown in the UI next to times; `offset` is informational.
DISPLAY_TIMEZONES: dict[str, dict[str, str]] = {
    "Asia/Kolkata": {"label": "IST", "offset": "+05:30"},
    "Asia/Kathmandu": {"label": "NPT", "offset": "+05:45"},
}
TIMEZONE_ALIASES = {"Asia/Calcutta": "Asia/Kolkata"}  # the old IANA name of the same zone
# Default display zone per MSISDN rule (used only when no display zone is configured).
RULE_DEFAULT_TIMEZONE = {"in-msisdn.v1": "Asia/Kolkata", "np-msisdn.v1": "Asia/Kathmandu"}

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
    "in-msisdn.v1": MsisdnRuleInfo("in-msisdn.v1", STATUS_CURRENT, "IN", "91", r"91[6-9][0-9]{9}", 12),
    "np-msisdn.v1": MsisdnRuleInfo("np-msisdn.v1", STATUS_LEGACY, "NP", "977", r"9779[0-9]{9}", 13),
}


def is_supported_rule(version: str | None) -> bool:
    return version in MSISDN_RULES


def rule_info(version: str) -> MsisdnRuleInfo:
    """Registry entry for `version`; raises KeyError for an unknown rule version."""
    return MSISDN_RULES[version]


def is_canonical_for_rule(version: str | None, value: str | None) -> bool:
    """True when `value` is canonical under the (supported) rule `version`."""
    return version in MSISDN_RULES and MSISDN_RULES[version].is_canonical(value)


def normalise_timezone(name: str) -> str:
    """Canonical IANA name for a configured zone (`Asia/Calcutta` -> `Asia/Kolkata`)."""
    return TIMEZONE_ALIASES.get(name, name)


def timezone_label(name: str) -> str:
    """UI label of a display zone (`IST`, `NPT`); other zones are labelled by their IANA name."""
    return DISPLAY_TIMEZONES.get(normalise_timezone(name), {}).get("label", name)


def default_display_timezone(rule_version: str | None) -> str:
    """Display zone used when none is configured: follows the active MSISDN rule."""
    return RULE_DEFAULT_TIMEZONE.get(rule_version or "", RULE_DEFAULT_TIMEZONE["np-msisdn.v1"])
