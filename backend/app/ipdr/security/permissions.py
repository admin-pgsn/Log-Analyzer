"""Role → permission mapping (ARCHITECTURE §7.2; single-profile role ``ipdr_user`` since 2026-11-11).

Admin manages users, operators and ingestion but **cannot read subscriber data**; Auditor can only
read the audit ledger. Identity-revealing access additionally needs an active unmask grant for an
open case (``app.security.masking``).
"""
from __future__ import annotations

DATA_READ_MASKED = "data.read_masked"     # search / view results with identifiers masked
DATA_ANALYSE = "data.analyse"             # analytics: timelines, maps, anomalies
NAT_RESOLVE = "nat.resolve"               # NAT/PAT attribution (identity-revealing; also needs a case)
CASE_MANAGE = "case.manage"               # open / close cases
UNMASK_REQUEST = "unmask.request"         # request a time-boxed unmask grant for a case
UNMASK_APPROVE = "unmask.approve"         # approve other people's unmask grants
EXPORT_CREATE = "export.create"           # court-oriented exports (SEC-13)
USERS_MANAGE = "users.manage"
OPERATORS_MANAGE = "operators.manage"
INGEST_MANAGE = "ingest.manage"
AUDIT_READ = "audit.read"

_INVESTIGATOR = {DATA_READ_MASKED, DATA_ANALYSE, NAT_RESOLVE, CASE_MANAGE, UNMASK_REQUEST}
ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    "viewer": frozenset({DATA_READ_MASKED}),
    "analyst": frozenset({DATA_READ_MASKED, DATA_ANALYSE}),
    "investigator": frozenset(_INVESTIGATOR),
    "supervisor": frozenset(_INVESTIGATOR | {UNMASK_APPROVE, EXPORT_CREATE}),
    "admin": frozenset({USERS_MANAGE, OPERATORS_MANAGE, INGEST_MANAGE}),
    "auditor": frozenset({AUDIT_READ}),
}
ALL_PERMISSIONS = frozenset().union(*ROLE_PERMISSIONS.values())
# Owner decision 2026-11-11 (single dashboard): one profile holds every IPDR permission, so the whole module works as
# one tool. The main application defines its own roles later and maps them onto these permission names (the
# integration contract); the six roles above stay available for that mapping. Masking by default, case scoping,
# audited unmasking and the audit trail apply to this profile exactly as to the others.
ROLE_PERMISSIONS["ipdr_user"] = ALL_PERMISSIONS
SUBSCRIBER_DATA = frozenset({DATA_READ_MASKED, DATA_ANALYSE, NAT_RESOLVE, UNMASK_REQUEST, UNMASK_APPROVE, EXPORT_CREATE})


def permissions_for(roles) -> frozenset[str]:
    out: set[str] = set()
    for r in roles:
        out |= ROLE_PERMISSIONS.get(r, frozenset())
    return frozenset(out)
