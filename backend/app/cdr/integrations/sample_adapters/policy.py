"""DEV-ONLY authorization and case-access adapters backed by a SAMPLE fixture.

* ``dev_policy`` (port ``authorization_service``) - stand-in for contract C-15;
* ``dev_sample`` (port ``case_access``) - stand-in for contract C-09.

The fixture (``dev_only/fixtures/security_sample.json``, label SAMPLE-D3-v1) maps SAMPLE
subjects directly to operation ids and to case actions. It is test data, NOT a role design:
there are no role names and no role-to-permission mapping. Only SAMPLE principals
(``principal.sample`` and subject prefix ``SAMPLE-D3-v1-``) can ever be allowed; anything
else is denied.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from pathlib import Path

from app.cdr.core.location_config import Settings
from app.cdr.integrations.ports import SecurityUnavailable
from app.cdr.security.context import (
    AuthorizationDecision,
    AuthorizationRequest,
    CaseAccessDecision,
    CaseAccessRequest,
    CaseAction,
    DecisionEffect,
    Principal,
)
from app.cdr.security.operations import ProtectedOperation
from app.cdr.integrations.sample_adapters import SAMPLE_DATASET

FIXTURE_FILE = Path(__file__).resolve().parent / "fixtures" / "security_sample.json"
SUBJECT_PREFIX = f"{SAMPLE_DATASET}-"


class SampleFixtureError(ValueError):
    pass


def _is_sample(principal: Principal) -> bool:
    return principal.sample and principal.subject_id.startswith(SUBJECT_PREFIX)


def _decision_id() -> str:
    return f"{SAMPLE_DATASET}-DEC-{uuid.uuid4().hex[:16]}"


def load_fixture(path: Path = FIXTURE_FILE) -> dict:
    data = json.loads(path.read_text(encoding="utf-8"))
    validate_fixture(data)
    return data


def validate_fixture(data: Mapping) -> None:
    if data.get("dataset") != SAMPLE_DATASET:
        raise SampleFixtureError(f"refusing security fixture not labelled {SAMPLE_DATASET}")
    for subject, operations in dict(data.get("operations", {})).items():
        if not str(subject).startswith(SUBJECT_PREFIX):
            raise SampleFixtureError("fixture subjects must be SAMPLE subjects")
        for op in operations:
            ProtectedOperation(op)  # unknown operation ids are refused (ValueError)
    for subject, cases in dict(data.get("cases", {})).items():
        if not str(subject).startswith(SUBJECT_PREFIX):
            raise SampleFixtureError("fixture subjects must be SAMPLE subjects")
        for actions in dict(cases).values():
            for action in actions:
                CaseAction(action)


class SamplePolicyAuthorizationService:
    """DEV-ONLY AuthorizationService: allow only operations listed for a SAMPLE subject."""

    def __init__(self, fixture: Mapping) -> None:
        validate_fixture(fixture)
        self._grants = {
            subject: frozenset(ProtectedOperation(op) for op in ops)
            for subject, ops in dict(fixture.get("operations", {})).items()
        }

    def __repr__(self) -> str:
        return f"SamplePolicyAuthorizationService(DEV-ONLY, subjects={len(self._grants)})"

    def decide(
        self, request: AuthorizationRequest, *, timeout_seconds: float
    ) -> AuthorizationDecision:
        if not _is_sample(request.principal):
            return AuthorizationDecision(request, DecisionEffect.DENY, "not_a_sample_principal")
        allowed = request.operation in self._grants.get(request.principal.subject_id, ())
        return AuthorizationDecision(
            request,
            DecisionEffect.ALLOW if allowed else DecisionEffect.DENY,
            "sample_policy_allow" if allowed else "not_in_sample_policy",
            _decision_id(),
        )


class SampleCaseAccessService:
    """DEV-ONLY CaseAccessService: allow only case actions listed for a SAMPLE subject."""

    def __init__(self, fixture: Mapping) -> None:
        validate_fixture(fixture)
        self._cases = {
            subject: {case: frozenset(CaseAction(a) for a in acts) for case, acts in cases.items()}
            for subject, cases in dict(fixture.get("cases", {})).items()
        }

    def __repr__(self) -> str:
        return f"SampleCaseAccessService(DEV-ONLY, subjects={len(self._cases)})"

    def check_case(
        self, request: CaseAccessRequest, *, timeout_seconds: float
    ) -> CaseAccessDecision:
        if not _is_sample(request.principal):
            return CaseAccessDecision(request, DecisionEffect.DENY, "not_a_sample_principal")
        actions = self._cases.get(request.principal.subject_id, {}).get(request.case_id, ())
        allowed = request.action in actions
        return CaseAccessDecision(
            request,
            DecisionEffect.ALLOW if allowed else DecisionEffect.DENY,
            "sample_member" if allowed else "not_a_sample_member",
            _decision_id(),
        )


def build_sample_authorization_service(settings: Settings) -> SamplePolicyAuthorizationService:
    if settings.is_production:
        raise SecurityUnavailable("DEV-ONLY authorization service refused in production")
    return SamplePolicyAuthorizationService(load_fixture())


def build_sample_case_access_service(settings: Settings) -> SampleCaseAccessService:
    if settings.is_production:
        raise SecurityUnavailable("DEV-ONLY case access service refused in production")
    return SampleCaseAccessService(load_fixture())
