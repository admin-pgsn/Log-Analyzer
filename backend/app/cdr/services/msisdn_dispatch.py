"""Choose the MSISDN rule by version (India migration Phase 2A).

`np-msisdn.v1` (`msisdn_rule.py`, legacy Nepal) and `in-msisdn.v1` (`in_msisdn_rule.py`, India)
are separate rules with separate canonical forms. Which one canonicalises NEW rows is a
deployment setting (`CDR_ACTIVE_MSISDN_RULE`, default `np-msisdn.v1` so that nothing changes
until the India deployment turns it on). A rule is never applied to a row labelled with the
other rule's version, and stored rows are never re-canonicalised here.
"""

from __future__ import annotations

from collections.abc import Callable

from app.cdr.services import in_msisdn_rule as india
from app.cdr.services import msisdn_rule as nepal
from app.cdr.services.country_profile import MSISDN_RULES

DEFAULT_RULE_VERSION = nepal.RULE_VERSION  # unchanged behaviour unless configured

_CANONICALISERS: dict[str, Callable] = {
    nepal.RULE_VERSION: nepal.canonical_msisdn,
    india.RULE_VERSION: india.canonical_msisdn,
}


def supported_rule_versions() -> tuple[str, ...]:
    return tuple(sorted(_CANONICALISERS))


def require_supported(version: str) -> str:
    """Return `version` when D1 can canonicalise under it; ValueError otherwise."""
    if version not in MSISDN_RULES:
        raise ValueError(f"Unknown MSISDN rule version {version!r}; supported: "
                         f"{', '.join(supported_rule_versions())}.")
    if version not in _CANONICALISERS:
        raise ValueError(f"MSISDN rule {version!r} is registered but not implemented in D1.")
    return version


def canonical_for(version: str, raw: str | None):
    """Canonicalise `raw` under rule `version` (result has .canonical, .reason, .rule_version)."""
    return _CANONICALISERS[require_supported(version)](raw)
