"""Developer 3 protected-operation catalogue (Phase 0 Step 7, Stage 7.1).

Status: operation ids are **PROPOSED** (decision D-02 in
docs/PHASE0_STEP7_SECURITY_IMPLEMENTATION_PLAN.md, section 3.4). They are the stable names D3
asks the shared authorization service (contract C-15) about.

D3 only *names* what it protects. It defines **no roles, no role names and no
role-to-permission assignments**: the shared platform team owns roles, permissions and their
assignment. Nothing in this module grants anything.
"""

from __future__ import annotations

import re
from enum import StrEnum

OPERATION_ID_PATTERN = re.compile(r"^cdr\.d3\.[a-z][a-z_]*(\.[a-z][a-z_]*)+$")


class ProtectedOperation(StrEnum):
    """Operation ids exactly as listed in the approved Step 7 plan (section 3.4)."""

    TOWER_READ = "cdr.d3.tower.read"
    TOWER_IMPORT = "cdr.d3.tower.import"
    TOWER_VERIFY = "cdr.d3.tower.verify"
    UPLOAD_REVIEW = "cdr.d3.upload.review"
    LOCATION_READ = "cdr.d3.location.read"
    INDICATOR_RUN = "cdr.d3.indicator.run"
    INDICATOR_READ = "cdr.d3.indicator.read"
    FINDING_WRITE = "cdr.d3.finding.write"
    FINDING_REVIEW = "cdr.d3.finding.review"
    IDENTIFIER_UNMASK = "cdr.d3.identifier.unmask"
    SUMMARY_WRITE = "cdr.d3.summary.write"
    SUMMARY_READ = "cdr.d3.summary.read"
    SUMMARY_FINALIZE = "cdr.d3.summary.finalize"
    REPORT_CREATE = "cdr.d3.report.create"
    REPORT_READ = "cdr.d3.report.read"
    REPORT_EXPORT = "cdr.d3.report.export"
    AUDIT_READ = "cdr.d3.audit.read"
    CUSTODY_READ = "cdr.d3.custody.read"
    EVIDENCE_VERIFY = "cdr.d3.evidence.verify"
    EVIDENCE_READ = "cdr.d3.evidence.read"
    GEOFILTER_QUERY = "cdr.d3.geofilter.query"
    OPS_OUTBOX = "cdr.d3.ops.outbox"


class CaseBinding(StrEnum):
    """Whether an authorization request for the operation must carry a case context."""

    REQUIRED = "required"  # case data: the resource must carry its (stored) case id
    NONE = "none"  # not case data (e.g. tower master data, operator tools)
    OPTIONAL = "optional"  # case-scoped or deployment-wide (plan: audit.read)


# Column "Case-bound" of the plan's catalogue table (section 3.4).
CASE_BINDING: dict[ProtectedOperation, CaseBinding] = {
    ProtectedOperation.TOWER_READ: CaseBinding.NONE,
    ProtectedOperation.TOWER_IMPORT: CaseBinding.NONE,
    ProtectedOperation.TOWER_VERIFY: CaseBinding.NONE,
    ProtectedOperation.UPLOAD_REVIEW: CaseBinding.NONE,
    ProtectedOperation.LOCATION_READ: CaseBinding.REQUIRED,
    ProtectedOperation.INDICATOR_RUN: CaseBinding.REQUIRED,
    ProtectedOperation.INDICATOR_READ: CaseBinding.REQUIRED,
    ProtectedOperation.FINDING_WRITE: CaseBinding.REQUIRED,
    ProtectedOperation.FINDING_REVIEW: CaseBinding.REQUIRED,
    ProtectedOperation.IDENTIFIER_UNMASK: CaseBinding.REQUIRED,
    ProtectedOperation.SUMMARY_WRITE: CaseBinding.REQUIRED,
    ProtectedOperation.SUMMARY_READ: CaseBinding.REQUIRED,
    ProtectedOperation.SUMMARY_FINALIZE: CaseBinding.REQUIRED,
    ProtectedOperation.REPORT_CREATE: CaseBinding.REQUIRED,
    ProtectedOperation.REPORT_READ: CaseBinding.REQUIRED,
    ProtectedOperation.REPORT_EXPORT: CaseBinding.REQUIRED,
    ProtectedOperation.AUDIT_READ: CaseBinding.OPTIONAL,
    ProtectedOperation.CUSTODY_READ: CaseBinding.REQUIRED,
    ProtectedOperation.EVIDENCE_VERIFY: CaseBinding.REQUIRED,
    ProtectedOperation.EVIDENCE_READ: CaseBinding.REQUIRED,
    ProtectedOperation.GEOFILTER_QUERY: CaseBinding.REQUIRED,
    ProtectedOperation.OPS_OUTBOX: CaseBinding.NONE,
}


def parse_operation(value: object) -> ProtectedOperation:
    """Return the catalogue entry for ``value``; anything not in the catalogue is rejected.

    There is no implicit or wildcard operation. The message never echoes the value.
    """
    if isinstance(value, ProtectedOperation):
        return value
    if isinstance(value, str):
        try:
            return ProtectedOperation(value)
        except ValueError:
            pass
    raise ValueError("unknown protected operation (not in the D3 operation catalogue)")
