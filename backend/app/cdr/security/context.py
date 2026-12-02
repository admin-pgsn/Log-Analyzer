"""Security types for the identity, authorization and case-access ports (Step 7, Stage 7.1).

Status: **D3-DESIGN** types for **PROPOSED** contracts C-10 (identity), C-15 (authorization
decision) and C-09 (case access). Stage 7.1 provides contracts and types only; no adapter,
no enforcement flow and no route protection exist yet (Stages 7.2 onward).

Rules built into these types (fail closed):

* A ``Principal`` exists only if every field is valid; there is no anonymous principal.
  It is created by an ``IdentityProvider`` from verified credentials, never from request
  headers such as ``X-User`` or body fields such as ``user_id``.
* An allow is never implied. ``evaluate_authorization`` / ``evaluate_case_access`` grant only
  when an explicit ALLOW decision exists **for exactly the question asked**, is still valid,
  and the principal is still valid. A missing decision, an unknown decision value, a
  decision for a different request, or an expired decision/principal all mean *deny*.
* Validation errors never echo submitted values. ``RequestCredentials`` never shows the
  credential in ``repr``/``str``.
* D3 defines no roles and no role-to-permission mapping. Operation ids come from
  ``app.cdr.security.operations`` (catalogue, PROPOSED).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum

from app.cdr.security.operations import CASE_BINDING, CaseBinding, ProtectedOperation, parse_operation

# Opaque, stable subject id from the shared identity service (no spaces, max 64 characters).
SUBJECT_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@-]{0,63}$")
CASE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
RESOURCE_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
REQUEST_ID_PATTERN = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
DECISION_ID_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")
REASON_CODE_PATTERN = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
OBLIGATION_PATTERN = re.compile(r"^[a-z][a-z0-9_.-]{0,63}$")
AUTH_METHOD_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,31}$")
# Issuer / audience / assurance level: printable ASCII without whitespace.
URI_LIKE_PATTERN = re.compile(r"^[\x21-\x7e]{1,256}$")
# mTLS client-certificate fingerprint (lowercase hex SHA-256).
CERT_FINGERPRINT_PATTERN = re.compile(r"^[0-9a-f]{64}$")

MAX_CREDENTIAL_CHARS = 8192
MAX_AUDIENCES = 16
MAX_AUTH_METHODS = 16
MAX_OBLIGATIONS = 16


class SecurityTypeError(ValueError):
    """Invalid security type value. Messages name the field, never the submitted value."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise SecurityTypeError(message)


def _matches(pattern: re.Pattern[str], value: object) -> bool:
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def _aware(value: object) -> bool:
    return isinstance(value, datetime) and value.utcoffset() is not None


def _enum(enum_type: type[StrEnum], value: object, name: str) -> StrEnum:
    if isinstance(value, enum_type):
        return value
    if isinstance(value, str):
        try:
            return enum_type(value)
        except ValueError:
            pass
    raise SecurityTypeError(f"{name} is not a valid {enum_type.__name__} value")


def _string_tuple(
    values: object, pattern: re.Pattern[str], name: str, *, max_items: int, allow_empty: bool
) -> tuple[str, ...]:
    _require(
        isinstance(values, Iterable) and not isinstance(values, str | bytes),
        f"{name} must be a sequence of strings",
    )
    items = tuple(values)  # type: ignore[arg-type]
    _require(allow_empty or len(items) > 0, f"{name} must not be empty")
    _require(len(items) <= max_items, f"{name} has too many entries")
    _require(all(_matches(pattern, item) for item in items), f"{name} contains an invalid entry")
    _require(len(set(items)) == len(items), f"{name} contains duplicates")
    return items


# --------------------------------------------------------------------------------------
# Identity (contract C-10, PROPOSED)
# --------------------------------------------------------------------------------------


class PrincipalKind(StrEnum):
    HUMAN = "human"  # a person; D3 does not know (and never decides) what they may do
    SERVICE = "service"  # another module or system component (contract C-16, PROPOSED)


@dataclass(frozen=True)
class AuthenticationContext:
    """How the principal was authenticated (MFA is a CONFIRMED requirement of the PDF)."""

    mfa: bool
    methods: tuple[str, ...] = ()  # e.g. ("pwd", "otp"); provider vocabulary, opaque to D3
    assurance_level: str | None = None  # provider assurance level, opaque to D3

    def __post_init__(self) -> None:
        _require(isinstance(self.mfa, bool), "mfa must be a boolean")
        object.__setattr__(
            self,
            "methods",
            _string_tuple(
                self.methods,
                AUTH_METHOD_PATTERN,
                "methods",
                max_items=MAX_AUTH_METHODS,
                allow_empty=True,
            ),
        )
        _require(
            self.assurance_level is None or _matches(URI_LIKE_PATTERN, self.assurance_level),
            "assurance_level is invalid",
        )


@dataclass(frozen=True)
class Principal:
    """An authenticated caller. Only an ``IdentityProvider`` creates principals.

    No password, token or other credential material is stored here.
    """

    subject_id: str
    kind: PrincipalKind
    issuer: str
    audience: tuple[str, ...]
    authenticated_at: datetime
    auth_context: AuthenticationContext
    expires_at: datetime | None = None
    not_before: datetime | None = None
    on_behalf_of: str | None = None  # human subject a SERVICE principal acts for (C-16)
    sample: bool = False  # True only for DEV-ONLY SAMPLE-D3-v1 principals (Stage 7.2)

    def __post_init__(self) -> None:
        _require(_matches(SUBJECT_ID_PATTERN, self.subject_id), "subject_id is invalid")
        object.__setattr__(self, "kind", _enum(PrincipalKind, self.kind, "kind"))
        _require(_matches(URI_LIKE_PATTERN, self.issuer), "issuer is invalid")
        object.__setattr__(
            self,
            "audience",
            _string_tuple(
                self.audience,
                URI_LIKE_PATTERN,
                "audience",
                max_items=MAX_AUDIENCES,
                allow_empty=False,
            ),
        )
        _require(_aware(self.authenticated_at), "authenticated_at must be timezone-aware")
        _require(
            isinstance(self.auth_context, AuthenticationContext),
            "auth_context must be an AuthenticationContext",
        )
        if self.expires_at is not None:
            _require(_aware(self.expires_at), "expires_at must be timezone-aware")
            _require(
                self.expires_at > self.authenticated_at, "expires_at must be after authenticated_at"
            )
        if self.not_before is not None:
            _require(_aware(self.not_before), "not_before must be timezone-aware")
            _require(
                self.expires_at is None or self.not_before < self.expires_at,
                "not_before must be before expires_at",
            )
        if self.on_behalf_of is not None:
            _require(
                self.kind is PrincipalKind.SERVICE,
                "on_behalf_of is only allowed for service principals",
            )
            _require(_matches(SUBJECT_ID_PATTERN, self.on_behalf_of), "on_behalf_of is invalid")
            _require(
                self.on_behalf_of != self.subject_id, "on_behalf_of must differ from subject_id"
            )
        _require(isinstance(self.sample, bool), "sample must be a boolean")

    def is_valid_at(self, now: datetime) -> bool:
        """True only inside the credential validity window (fail closed on a naive ``now``)."""
        if not _aware(now):
            return False
        if self.not_before is not None and now < self.not_before:
            return False
        return self.expires_at is None or now < self.expires_at

    def accepts_audience(self, audience: str) -> bool:
        return audience in self.audience


@dataclass(frozen=True)
class RequestCredentials:
    """Credential material handed to ``IdentityProvider.authenticate``. Never logged or stored.

    Deliberately has **no** field for user names or identity headers (``X-User``,
    ``X-Forwarded-User``, ...) and no field for a ``user_id`` from a request body: identity is
    only ever derived from verifiable credentials by the identity provider. The credential
    format is open (decision D-01); this type stays provider-neutral.
    """

    authorization: str | None = field(default=None, repr=False)  # raw Authorization header
    client_certificate_sha256: str | None = None  # mTLS fingerprint, if used (D-01)
    request_id: str | None = None

    def __post_init__(self) -> None:
        if self.authorization is not None:
            _require(isinstance(self.authorization, str), "authorization must be a string")
            _require(
                0 < len(self.authorization) <= MAX_CREDENTIAL_CHARS,
                "authorization is empty or too long",
            )
            _require(
                all(0x20 <= ord(c) <= 0x7E for c in self.authorization),
                "authorization contains characters that are not printable ASCII",
            )
        _require(
            self.client_certificate_sha256 is None
            or _matches(CERT_FINGERPRINT_PATTERN, self.client_certificate_sha256),
            "client_certificate_sha256 is invalid",
        )
        _require(
            self.request_id is None or _matches(REQUEST_ID_PATTERN, self.request_id),
            "request_id is invalid",
        )

    @property
    def present(self) -> bool:
        """False when no credential at all was supplied (never means 'authenticated')."""
        return self.authorization is not None or self.client_certificate_sha256 is not None

    def __repr__(self) -> str:
        shown = "<redacted>" if self.authorization is not None else "None"
        return (
            f"RequestCredentials(authorization={shown}, "
            f"client_certificate_sha256={self.client_certificate_sha256!r}, "
            f"request_id={self.request_id!r})"
        )

    __str__ = __repr__


# --------------------------------------------------------------------------------------
# Resources, authorization (C-15) and case access (C-09), all PROPOSED
# --------------------------------------------------------------------------------------


class ResourceType(StrEnum):
    """What an operation acts on (PROPOSED; plan section 3.3 lists the first seven)."""

    CASE = "case"
    EVIDENCE = "evidence"
    FILE = "file"
    REPORT = "report"
    SUMMARY = "summary"
    TOWER_DATASET = "tower_dataset"
    OUTBOX_EVENT = "outbox_event"
    FINDING = "finding"  # PROPOSED addition: target of cdr.d3.finding.review


@dataclass(frozen=True)
class ResourceRef:
    """A protected resource. ``case_id`` must come from **stored** data, never the request."""

    type: ResourceType
    id: str | None = None
    case_id: str | None = None

    def __post_init__(self) -> None:
        object.__setattr__(self, "type", _enum(ResourceType, self.type, "resource type"))
        _require(
            self.id is None or _matches(RESOURCE_ID_PATTERN, self.id), "resource id is invalid"
        )
        _require(
            self.case_id is None or _matches(CASE_ID_PATTERN, self.case_id), "case_id is invalid"
        )
        if self.type is ResourceType.CASE:
            _require(
                self.case_id is not None and self.id == self.case_id,
                "a case resource needs id == case_id",
            )

    @classmethod
    def case(cls, case_id: str) -> ResourceRef:
        return cls(ResourceType.CASE, case_id, case_id)


class DecisionEffect(StrEnum):
    ALLOW = "allow"
    DENY = "deny"


def effect_from_provider(raw: object) -> DecisionEffect:
    """Map a provider's raw decision value. ONLY the exact string ``"allow"`` allows.

    ``None``, ``True``, ``"Allow"``, ``"permit"``, ``"not_applicable"``, ``"indeterminate"``
    and every other value mean DENY.
    """
    if isinstance(raw, DecisionEffect):
        return raw
    if type(raw) is str and raw == DecisionEffect.ALLOW.value:
        return DecisionEffect.ALLOW
    return DecisionEffect.DENY


class CaseAction(StrEnum):
    """Purpose of a case access check (PROPOSED examples from the Step 7 plan, section 5.3)."""

    VIEW = "view"
    ANALYSE = "analyse"
    EXPORT = "export"
    VERIFY = "verify"


@dataclass(frozen=True)
class AuthorizationRequest:
    """The question asked to the shared authorization service (C-15)."""

    principal: Principal
    operation: ProtectedOperation
    resource: ResourceRef
    request_id: str | None = None

    def __post_init__(self) -> None:
        _require(isinstance(self.principal, Principal), "principal is required")
        try:
            operation = parse_operation(self.operation)
        except ValueError as exc:
            raise SecurityTypeError(str(exc)) from None
        object.__setattr__(self, "operation", operation)
        _require(isinstance(self.resource, ResourceRef), "resource is required")
        if CASE_BINDING[operation] is CaseBinding.REQUIRED:
            _require(
                self.resource.case_id is not None,
                "this operation is case-bound: the resource must carry its case_id",
            )
        _require(
            self.request_id is None or _matches(REQUEST_ID_PATTERN, self.request_id),
            "request_id is invalid",
        )

    @property
    def case_id(self) -> str | None:
        return self.resource.case_id


def _validate_decision_fields(
    reason_code: object, decision_id: object, valid_until: object
) -> None:
    _require(_matches(REASON_CODE_PATTERN, reason_code), "reason_code is invalid")
    _require(
        decision_id is None or _matches(DECISION_ID_PATTERN, decision_id), "decision_id is invalid"
    )
    _require(valid_until is None or _aware(valid_until), "valid_until must be timezone-aware")


@dataclass(frozen=True)
class AuthorizationDecision:
    """Answer from the authorization service, bound to the request it answers."""

    request: AuthorizationRequest
    effect: DecisionEffect
    reason_code: str
    decision_id: str | None = None  # provider reference, for audit (C-05)
    obligations: tuple[str, ...] = ()  # e.g. ("mask_identifiers",)
    valid_until: datetime | None = None

    def __post_init__(self) -> None:
        _require(isinstance(self.request, AuthorizationRequest), "request is required")
        _require(isinstance(self.effect, DecisionEffect), "effect must be a DecisionEffect")
        _validate_decision_fields(self.reason_code, self.decision_id, self.valid_until)
        object.__setattr__(
            self,
            "obligations",
            _string_tuple(
                self.obligations,
                OBLIGATION_PATTERN,
                "obligations",
                max_items=MAX_OBLIGATIONS,
                allow_empty=True,
            ),
        )


@dataclass(frozen=True)
class CaseAccessRequest:
    """The question asked to the shared case-management service (C-09)."""

    principal: Principal
    case_id: str
    action: CaseAction
    request_id: str | None = None

    def __post_init__(self) -> None:
        _require(isinstance(self.principal, Principal), "principal is required")
        _require(_matches(CASE_ID_PATTERN, self.case_id), "case_id is invalid")
        object.__setattr__(self, "action", _enum(CaseAction, self.action, "action"))
        _require(
            self.request_id is None or _matches(REQUEST_ID_PATTERN, self.request_id),
            "request_id is invalid",
        )


@dataclass(frozen=True)
class CaseAccessDecision:
    """Answer from the case-management service, bound to the request it answers."""

    request: CaseAccessRequest
    effect: DecisionEffect
    reason_code: str
    decision_id: str | None = None
    valid_until: datetime | None = None

    def __post_init__(self) -> None:
        _require(isinstance(self.request, CaseAccessRequest), "request is required")
        _require(isinstance(self.effect, DecisionEffect), "effect must be a DecisionEffect")
        _validate_decision_fields(self.reason_code, self.decision_id, self.valid_until)


# --------------------------------------------------------------------------------------
# Fail-closed evaluation (pure functions; enforcement flow comes in Stage 7.3)
# --------------------------------------------------------------------------------------


class EvaluationReason(StrEnum):
    """Why an evaluation allowed or denied. Safe to log and to put in audit events."""

    ALLOWED = "allowed"
    NO_DECISION = "d3.no_decision"
    INVALID_DECISION = "d3.invalid_decision"
    REQUEST_MISMATCH = "d3.decision_request_mismatch"
    DECISION_EXPIRED = "d3.decision_expired"
    PRINCIPAL_NOT_VALID = "d3.principal_not_valid"
    INVALID_CLOCK = "d3.invalid_clock"
    DENIED = "denied"  # explicit deny from the provider


@dataclass(frozen=True)
class Evaluation:
    allowed: bool
    reason: EvaluationReason
    decision_id: str | None = None
    provider_reason_code: str | None = None


def _deny(reason: EvaluationReason) -> Evaluation:
    return Evaluation(allowed=False, reason=reason)


def _evaluate(decision: object, decision_type: type, request: object, now: datetime) -> Evaluation:
    if not _aware(now):
        return _deny(EvaluationReason.INVALID_CLOCK)
    if decision is None:
        return _deny(EvaluationReason.NO_DECISION)
    if not isinstance(decision, decision_type):
        return _deny(EvaluationReason.INVALID_DECISION)
    if decision.request != request:  # type: ignore[attr-defined]
        return _deny(EvaluationReason.REQUEST_MISMATCH)
    if not decision.request.principal.is_valid_at(now):  # type: ignore[attr-defined]
        return _deny(EvaluationReason.PRINCIPAL_NOT_VALID)
    valid_until = decision.valid_until  # type: ignore[attr-defined]
    if valid_until is not None and now >= valid_until:
        return _deny(EvaluationReason.DECISION_EXPIRED)
    decision_id = decision.decision_id  # type: ignore[attr-defined]
    provider_reason = decision.reason_code  # type: ignore[attr-defined]
    if decision.effect is not DecisionEffect.ALLOW:  # type: ignore[attr-defined]
        return Evaluation(False, EvaluationReason.DENIED, decision_id, provider_reason)
    return Evaluation(True, EvaluationReason.ALLOWED, decision_id, provider_reason)


def evaluate_authorization(
    decision: AuthorizationDecision | None, request: AuthorizationRequest, *, now: datetime
) -> Evaluation:
    """Allow only for an explicit, current ALLOW decision answering exactly ``request``."""
    return _evaluate(decision, AuthorizationDecision, request, now)


def evaluate_case_access(
    decision: CaseAccessDecision | None, request: CaseAccessRequest, *, now: datetime
) -> Evaluation:
    """Allow only for an explicit, current ALLOW case decision answering exactly ``request``."""
    return _evaluate(decision, CaseAccessDecision, request, now)


# --------------------------------------------------------------------------------------
# Per-request security context (Stage 7.3; deferred from 7.1, see plan section 5.3a)
# --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RecordedDecision:
    """One decision made during a request (kept for audit; never cached across requests)."""

    kind: str  # "authorization" | "case_access"
    subject: str  # operation id or case action
    resource_type: str
    resource_id: str | None
    case_id: str | None
    allowed: bool
    reason: str
    decision_id: str | None = None
    obligations: tuple[str, ...] = ()


@dataclass
class SecurityContext:
    """Security facts for ONE request. Created only by the enforcement dependencies.

    Lives in a context variable for the duration of the request and is cleared afterwards;
    nothing is shared between requests.
    """

    principal: Principal
    request_id: str | None
    decisions: list[RecordedDecision] = field(default_factory=list)
    # Set only by ``protect(..., export=True)``; ``authorized_export`` refuses otherwise.
    export_route: bool = False

    def __post_init__(self) -> None:
        _require(isinstance(self.principal, Principal), "principal is required")

    def allowed(self, operation: ProtectedOperation, case_id: str | None) -> bool:
        """True only if an ALLOW authorization decision for ``operation`` (and case) was made."""
        return any(
            d.kind == "authorization"
            and d.allowed
            and d.subject == operation.value
            and d.case_id == case_id
            for d in self.decisions
        )

    def obligations_for(self, operation: ProtectedOperation, case_id: str | None) -> set[str]:
        return {
            o
            for d in self.decisions
            if d.kind == "authorization"
            and d.allowed
            and d.subject == operation.value
            and d.case_id == case_id
            for o in d.obligations
        }
