"""Rule-aware phone number handling for search and analytics (India migration Phase 2C).

Two MSISDN rules exist: `np-msisdn.v1` (legacy Nepal, `phone.py`) and `in-msisdn.v1` (India,
`in_phone.py`). Stored canonical values are never re-derived here: in ``CDR_SOURCE=c01_view``
mode D2 reads Developer 1's canonical columns and each row's own ``msisdn_rule_version``.
This module only normalises what an ANALYST TYPES (search box, focus number, counterparty)
under the SELECTED rule: the active rule from the settings (``CDR_ACTIVE_MSISDN_RULE``,
default ``in-msisdn.v1``, India; ``np-msisdn.v1``, Nepal, is legacy and must be set explicitly) or, for the
search endpoint, an explicit ``msisdn_rule`` request parameter.

Canonical values of the two rules never collide (Nepal ``9779...``, 13 digits; India
``91[6-9]...``, 12 digits), so a number typed under one rule never matches a row of the other
rule by accident, and a mixed result can hold both. Nothing is guessed: input without a
canonical value under the selected rule is refused or matched verbatim exactly as before.
"""

from __future__ import annotations

from app.cdr.core.analytics_config import get_settings
from app.cdr.utils import in_phone as india
from app.cdr.utils import phone as nepal
from app.cdr.utils.country_profile import MSISDN_RULES, is_canonical_for_rule
from app.cdr.utils.phone import partial_number_pattern  # rule-independent (digits typed only)

__all__ = [
    "canonical_msisdn", "canonical_number", "require_canonical", "partial_number_pattern",
    "NonCanonicalNumber", "resolve_rule", "supported_rule_versions", "is_canonical_for_rule",
]

_CANONICALISERS = {
    nepal.RULE_VERSION: nepal.canonical_msisdn,
    india.RULE_VERSION: india.canonical_msisdn,
}
_EXAMPLES = {
    nepal.RULE_VERSION: "a Nepal mobile number such as 98XXXXXXXX or 9779XXXXXXXXX",
    india.RULE_VERSION: "an Indian mobile number such as 98XXXXXXXX, 098XXXXXXXX or +9198XXXXXXXX",
}


class NonCanonicalNumber(nepal.NonCanonicalNumber):
    """A number given for identity-based analysis has no canonical value (-> HTTP 422)."""

    def __init__(self, label: str, reason, rule_version: str) -> None:
        self.reason = reason
        self.rule_version = rule_version
        ValueError.__init__(
            self,
            f"{label} has no canonical {rule_version} number ({reason.value}). Identity-based "
            f"analysis needs {_EXAMPLES[rule_version]}.",
        )


def supported_rule_versions() -> tuple[str, ...]:
    return tuple(sorted(_CANONICALISERS))


def resolve_rule(rule_version: str | None = None) -> str:
    """The rule to apply: `rule_version` if given, else the active rule of the settings."""
    chosen = rule_version or get_settings().msisdn_rule_version
    if chosen not in MSISDN_RULES:
        raise ValueError(
            f"Unknown MSISDN rule {chosen!r}; supported: {', '.join(supported_rule_versions())}."
        )
    if chosen not in _CANONICALISERS:
        raise ValueError(f"MSISDN rule {chosen!r} is registered but not implemented in D2.")
    return chosen


def canonical_msisdn(raw: str | None, rule_version: str | None = None):
    """Canonicalise typed input under the selected rule (result: .canonical, .reason, .rule_version)."""
    return _CANONICALISERS[resolve_rule(rule_version)](raw)


def canonical_number(value: str | None, rule_version: str | None = None) -> str | None:
    return canonical_msisdn(value, rule_version).canonical


def require_canonical(value: str, label: str = "The number", rule_version: str | None = None) -> str:
    """Canonical value for identity-based analysis; raises ``NonCanonicalNumber`` otherwise."""
    rule = resolve_rule(rule_version)
    result = _CANONICALISERS[rule](value)
    if result.canonical is None:
        raise NonCanonicalNumber(label, result.reason or nepal.MsisdnReason.INVALID, rule)
    return result.canonical
