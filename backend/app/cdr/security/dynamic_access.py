"""CDR-HOST: dynamic policy / case-access adapters for the host-managed D3 sidecar.

The reference stack (serve_d3.py) built a fixed policy fixture from users.json. Here the host owns authentication
and case access; it asks the loopback token endpoint for a SAMPLE token per (user, case, role). Each token's subject
is registered in-process together with its role tag and its ONE case:

    subject = "SAMPLE-D3-v1-user-it-" + <readable user, max 24 chars> + "." + sha256([user, case, role])[:16]

so D3's own audit rows show who acted, the mapping is injective (up to a 64-bit hash collision) and the string matches
D3's SUBJECT_ID_PATTERN (<= 64 chars). The adapters below are subclasses of D3's DEV-ONLY sample adapters; D3's own
``app/`` code is untouched.

Operation rights per tag (OPS is the list of serve_d3.py):
  analyst   OPS
  viewer    OPS entries ending in ".read" only
  importer  OPS + cdr.d3.tower.import
  releaser  OPS + cdr.d3.upload.review + cdr.d3.tower.verify          (nobody holds import AND release)
Case rights: ACTIONS (view, analyse, export, verify) on the registered case ONLY, for every tag. Unregistered subjects
and any other case id are denied, including for resource-based routes (evidence/file ids), because D3 resolves the
stored case of the resource and asks check_case with that case id.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
from pathlib import Path

from app.cdr.integrations.ports import SecurityUnavailable  # noqa: F401  (re-exported for callers)
from app.cdr.security.context import (
    AuthorizationDecision,
    AuthorizationRequest,
    CaseAccessDecision,
    CaseAccessRequest,
    CaseAction,
    DecisionEffect,
    SUBJECT_ID_PATTERN,
    CASE_ID_PATTERN,
)
from app.cdr.security.operations import ProtectedOperation
from app.cdr.integrations.sample_adapters.policy import (
    SampleCaseAccessService,
    SamplePolicyAuthorizationService,
    _decision_id,
    _is_sample,
)

SUBJECT_PREFIX = "SAMPLE-D3-v1-user-it-"
OPS = ["cdr.d3.location.read", "cdr.d3.indicator.run", "cdr.d3.indicator.read", "cdr.d3.summary.read",
       "cdr.d3.summary.write", "cdr.d3.report.create", "cdr.d3.report.read", "cdr.d3.report.export",
       "cdr.d3.tower.read", "cdr.d3.audit.read", "cdr.d3.custody.read", "cdr.d3.evidence.verify",
       "cdr.d3.evidence.read"]
ACTIONS = ["view", "analyse", "export", "verify"]
TOWER_RIGHTS = {"importer": ["cdr.d3.tower.import"], "releaser": ["cdr.d3.upload.review", "cdr.d3.tower.verify"]}
TAGS = ("analyst", "importer", "releaser", "viewer")


def operations_for(tag: str) -> frozenset[ProtectedOperation]:
    if tag == "viewer":
        ops = [op for op in OPS if op.endswith(".read")]
    elif tag in TAGS:
        ops = OPS + TOWER_RIGHTS.get(tag, [])
    else:
        ops = []
    return frozenset(ProtectedOperation(op) for op in ops)


def build_subject(user: str, case: str, tag: str) -> str:
    readable = re.sub(r"[^A-Za-z0-9._@-]", "_", user)[:24] or "user"
    digest = hashlib.sha256(json.dumps([user, case, tag]).encode("utf-8")).hexdigest()[:16]
    subject = f"{SUBJECT_PREFIX}{readable}.{digest}"
    if not SUBJECT_ID_PATTERN.fullmatch(subject):  # cannot happen with the sanitising above; belt and braces
        raise ValueError("cannot build a valid subject id")
    return subject


class Registry:
    """Thread-safe map subject -> (tag, case), kept in memory and (optionally) in an append-only JSON-lines file.

    The file lets registrations survive a restart of the D3 process: the host caches tokens for minutes and the
    tokens themselves stay valid across restarts (persisted key ring), so the mapping must too.
    One line per distinct (user, case, role); the file never holds credentials.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, tuple[str, str]] = {}
        self._path = path
        if path is not None and path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                try:
                    rec = json.loads(line)
                    if rec["t"] in TAGS and CASE_ID_PATTERN.fullmatch(rec["c"]) and SUBJECT_ID_PATTERN.fullmatch(rec["s"]):
                        self._items[rec["s"]] = (rec["t"], rec["c"])
                except (ValueError, KeyError, TypeError):
                    continue  # a torn last line (crash while writing) is ignored

    def register(self, user: str, case: str, tag: str) -> str:
        if tag not in TAGS:
            raise ValueError(f"role must be one of {', '.join(TAGS)}")
        if not isinstance(user, str) or not user.strip() or len(user) > 256:
            raise ValueError("user is required")
        if not isinstance(case, str) or not CASE_ID_PATTERN.fullmatch(case):
            raise ValueError("case is not a valid case id")
        subject = build_subject(user, case, tag)
        with self._lock:
            if self._items.get(subject) != (tag, case):
                self._items[subject] = (tag, case)
                if self._path is not None:
                    with self._path.open("a", encoding="utf-8") as handle:
                        handle.write(json.dumps({"s": subject, "t": tag, "c": case}) + "\n")
        return subject

    def get(self, subject: str) -> tuple[str, str] | None:
        with self._lock:
            return self._items.get(subject)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


class DynamicPolicyAuthorizationService(SamplePolicyAuthorizationService):
    """Operation rights by the registered tag of the subject (see module doc)."""

    def __init__(self, registry: Registry) -> None:  # noqa: D107 - the fixture-based constructor is not used
        self._registry = registry
        self._grants = {}

    def __repr__(self) -> str:
        return f"DynamicPolicyAuthorizationService(DEV-ONLY, subjects={len(self._registry)})"

    def decide(self, request: AuthorizationRequest, *, timeout_seconds: float) -> AuthorizationDecision:
        if not _is_sample(request.principal):
            return AuthorizationDecision(request, DecisionEffect.DENY, "not_a_sample_principal")
        entry = self._registry.get(request.principal.subject_id)
        allowed = entry is not None and request.operation in operations_for(entry[0])
        return AuthorizationDecision(
            request,
            DecisionEffect.ALLOW if allowed else DecisionEffect.DENY,
            "sample_policy_allow" if allowed else "not_in_sample_policy",
            _decision_id(),
        )


class DynamicCaseAccessService(SampleCaseAccessService):
    """The registered subject may act on its ONE registered case, with every case action."""

    def __init__(self, registry: Registry) -> None:  # noqa: D107
        self._registry = registry
        self._cases = {}

    def __repr__(self) -> str:
        return f"DynamicCaseAccessService(DEV-ONLY, subjects={len(self._registry)})"

    def check_case(self, request: CaseAccessRequest, *, timeout_seconds: float) -> CaseAccessDecision:
        if not _is_sample(request.principal):
            return CaseAccessDecision(request, DecisionEffect.DENY, "not_a_sample_principal")
        entry = self._registry.get(request.principal.subject_id)
        allowed = (entry is not None and request.case_id == entry[1]
                   and request.action in {CaseAction(a) for a in ACTIONS})
        return CaseAccessDecision(
            request,
            DecisionEffect.ALLOW if allowed else DecisionEffect.DENY,
            "sample_member" if allowed else "not_a_sample_member",
            _decision_id(),
        )
