"""Fail-closed enforcement for D3 routes (Step 7, Stage 7.3).

Usage on a route (every non-public route MUST use ``protect``; the route guard refuses
application start-up otherwise)::

    @router.get("/cases/{case_id}/timeline")
    def timeline(ctx: SecurityContext = protect(
        ProtectedOperation.LOCATION_READ,
        resource=case_from_path("case_id"),
        case_action=CaseAction.VIEW,
    )): ...

Order of checks (approved plan, section 3.2): credential -> identity (C-10) -> case access
(C-09, when the resource carries a case) -> authorization decision (C-15). Every failure is
a refusal:

* missing / malformed / invalid / expired credential, wrong audience, SAMPLE principal in
  production -> 401 ``UNAUTHENTICATED`` (+ ``WWW-Authenticate``; same body for every cause)
* operation not allowed, missing or unknown decision -> 403 ``FORBIDDEN``
* case not allowed -> 403 ``CASE_ACCESS_DENIED`` (404 ``NOT_FOUND`` for object lookups,
  decision D-07 PROPOSED)
* port error, timeout or missing adapter -> 503 ``UPSTREAM_UNAVAILABLE`` (never allow)

Protected responses carry ``Cache-Control: no-store``.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator, Callable
from contextvars import ContextVar
from datetime import UTC, datetime
from typing import Any

from fastapi import Depends, FastAPI, Request, Response
from fastapi.responses import JSONResponse
from starlette.concurrency import run_in_threadpool

from app.cdr.api.errors import ApiError, ErrorCode, error_payload
from app.cdr.api.request_context import current_request_id
from app.cdr.integrations.ports import InvalidCredentials, SecurityPortError
from app.cdr.security.context import (
    AuthorizationRequest,
    CaseAccessRequest,
    CaseAction,
    Evaluation,
    RecordedDecision,
    ResourceRef,
    ResourceType,
    SecurityContext,
    SecurityTypeError,
    evaluate_authorization,
    evaluate_case_access,
)
from app.cdr.security.credentials import credentials_from_request
from app.cdr.security.operations import (
    CASE_BINDING,
    CaseBinding,
    ProtectedOperation,
    parse_operation,
)
from app.cdr.security.runtime import SecurityServices

logger = logging.getLogger("d3.security")

SECURITY_MARKER = "__d3_security__"
OPERATION_MARKER = "__d3_operation__"
EXPORT_MARKER = "__d3_export__"
# Operations that release data out of D3 and therefore need the export tag (Stage 7.5).
EXPORT_OPERATIONS = frozenset({ProtectedOperation.REPORT_EXPORT})
WWW_AUTHENTICATE = 'Bearer realm="cdr-d3"'  # scheme PROPOSED (decision D-01)
NO_STORE = {"Cache-Control": "no-store"}

MSG_UNAUTHENTICATED = "Authentication is required."
MSG_FORBIDDEN = "You do not have permission to perform this action."
MSG_CASE_DENIED = "Access to this case is not permitted."
MSG_NOT_FOUND = "The requested resource was not found."
MSG_UNAVAILABLE = "A security service is unavailable."

# Resource type used when a non-case operation is protected without an explicit resource.
DEFAULT_RESOURCE_TYPE: dict[ProtectedOperation, ResourceType] = {
    ProtectedOperation.TOWER_READ: ResourceType.TOWER_DATASET,
    ProtectedOperation.TOWER_IMPORT: ResourceType.TOWER_DATASET,
    ProtectedOperation.TOWER_VERIFY: ResourceType.TOWER_DATASET,
    ProtectedOperation.UPLOAD_REVIEW: ResourceType.FILE,
    ProtectedOperation.OPS_OUTBOX: ResourceType.OUTBOX_EVENT,
}

_current: ContextVar[SecurityContext | None] = ContextVar("d3_security_context", default=None)


def current_security_context() -> SecurityContext | None:
    return _current.get()


class SecurityApiError(ApiError):
    """ApiError with extra response headers (WWW-Authenticate, no-store)."""

    def __init__(
        self, status_code: int, code: ErrorCode, message: str, headers: dict | None = None
    ) -> None:
        super().__init__(status_code, code, message)
        self.headers = {**NO_STORE, **(headers or {})}


def unauthenticated() -> SecurityApiError:
    return SecurityApiError(
        401, ErrorCode.UNAUTHENTICATED, MSG_UNAUTHENTICATED, {"WWW-Authenticate": WWW_AUTHENTICATE}
    )


def forbidden() -> SecurityApiError:
    return SecurityApiError(403, ErrorCode.FORBIDDEN, MSG_FORBIDDEN)


def case_denied(hide_existence: bool) -> SecurityApiError:
    if hide_existence:
        return SecurityApiError(404, ErrorCode.NOT_FOUND, MSG_NOT_FOUND)
    return SecurityApiError(403, ErrorCode.CASE_ACCESS_DENIED, MSG_CASE_DENIED)


def unavailable() -> SecurityApiError:
    return SecurityApiError(503, ErrorCode.UPSTREAM_UNAVAILABLE, MSG_UNAVAILABLE)


async def _security_error_handler(_: Request, exc: SecurityApiError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.code, exc.message, exc.details),
        headers=exc.headers,
    )


def register_security_handlers(app: FastAPI) -> None:
    app.add_exception_handler(SecurityApiError, _security_error_handler)  # type: ignore[arg-type]


def _now() -> datetime:
    return datetime.now(UTC)


def _audit(services: SecurityServices, method: str, **kwargs: Any) -> None:
    """Record a security event; a recording failure never turns a refusal into an allow."""
    auditor = services.auditor
    if auditor is None:
        return
    try:
        getattr(auditor, method)(**kwargs)
    except Exception as exc:  # noqa: BLE001 - the request is refused anyway
        logger.error("security audit event not recorded (%s, %s)", method, type(exc).__name__)


# ----------------------------------------------------------------------------- core (sync)
def authenticate_request(services: SecurityServices, connection: Request) -> SecurityContext:
    """Credential -> principal -> SecurityContext. Raises SecurityApiError on any failure."""
    request_id = current_request_id()
    if services.settings.is_production and services.auditor is None:
        # Production must be able to record security events (D3_DATABASE_URL): fail closed.
        logger.error("security auditor not configured in production; request refused")
        raise unavailable()
    try:
        credentials = credentials_from_request(connection)
        principal = services.authenticate(credentials)
    except InvalidCredentials as exc:
        _audit(services, "authentication_failed", reason=exc.code, request_id=request_id)
        raise unauthenticated() from None
    except SecurityPortError as exc:
        _audit(
            services,
            "port_unavailable",
            port="identity_provider",
            reason=exc.code,
            request_id=request_id,
        )
        raise unavailable() from None
    settings = services.settings
    if (
        not principal.is_valid_at(_now())
        or not principal.accepts_audience(settings.security_audience)
        or (settings.is_production and principal.sample)
    ):
        _audit(
            services,
            "authentication_failed",
            reason="principal_not_acceptable",
            request_id=request_id,
        )
        raise unauthenticated()
    return SecurityContext(principal=principal, request_id=request_id)


def _record(
    ctx: SecurityContext,
    kind: str,
    subject: str,
    resource: ResourceRef,
    evaluation: Evaluation,
    obligations: tuple[str, ...] = (),
) -> RecordedDecision:
    recorded = RecordedDecision(
        kind=kind,
        subject=subject,
        resource_type=resource.type.value,
        resource_id=resource.id,
        case_id=resource.case_id,
        allowed=evaluation.allowed,
        reason=evaluation.provider_reason_code or evaluation.reason.value,
        decision_id=evaluation.decision_id,
        obligations=obligations,
    )
    ctx.decisions.append(recorded)
    return recorded


def enforce(
    services: SecurityServices,
    ctx: SecurityContext,
    operation: ProtectedOperation,
    resource: ResourceRef,
    *,
    case_action: CaseAction | None = None,
    hide_existence: bool = False,
) -> None:
    """Case check (if the resource has a case) then authorization; raise unless both allow."""
    operation = parse_operation(operation)
    if resource.case_id is not None:
        if case_action is None:
            raise forbidden()  # a case-bound check without a declared action is refused
        case_request = CaseAccessRequest(
            ctx.principal, resource.case_id, case_action, ctx.request_id
        )
        try:
            case_decision = services.check_case(case_request)
        except SecurityPortError as exc:
            _audit(
                services,
                "port_unavailable",
                port="case_access",
                reason=exc.code,
                request_id=ctx.request_id,
                principal=ctx.principal,
            )
            raise unavailable() from None
        case_eval = evaluate_case_access(case_decision, case_request, now=_now())
        recorded = _record(ctx, "case_access", case_action.value, resource, case_eval)
        if not case_eval.allowed:
            _audit(services, "access_denied", ctx=ctx, decision=recorded, operation=operation.value)
            raise case_denied(hide_existence)

    try:
        request = AuthorizationRequest(ctx.principal, operation, resource, ctx.request_id)
    except SecurityTypeError:
        # e.g. a case-bound operation on an object without a stored case: refuse.
        raise case_denied(hide_existence) if hide_existence else forbidden() from None
    try:
        decision = services.decide(request)
    except SecurityPortError as exc:
        _audit(
            services,
            "port_unavailable",
            port="authorization_service",
            reason=exc.code,
            request_id=ctx.request_id,
            principal=ctx.principal,
        )
        raise unavailable() from None
    evaluation = evaluate_authorization(decision, request, now=_now())
    obligations = decision.obligations if (decision is not None and evaluation.allowed) else ()
    recorded = _record(ctx, "authorization", operation.value, resource, evaluation, obligations)
    if not evaluation.allowed:
        _audit(services, "access_denied", ctx=ctx, decision=recorded, operation=operation.value)
        raise forbidden()
    if operation is ProtectedOperation.IDENTIFIER_UNMASK:
        # Unmasking is only usable once its audit event is durably recorded (fail closed).
        try:
            if services.auditor is None:
                raise RuntimeError("no security auditor configured")
            services.auditor.identifier_unmasked(ctx=ctx, decision=recorded)
        except Exception as exc:  # noqa: BLE001
            logger.error("unmask not audited, refused (%s)", type(exc).__name__)
            ctx.decisions.remove(recorded)
            raise unavailable() from None


# ----------------------------------------------------------------------------- dependencies
def services_of(request: Request) -> SecurityServices:
    services = getattr(request.app.state, "security", None)
    if not isinstance(services, SecurityServices):
        raise unavailable()
    return services


async def _context_for(request: Request) -> SecurityContext:
    existing = getattr(request.state, "security_context", None)
    if isinstance(existing, SecurityContext):
        return existing
    ctx = await run_in_threadpool(authenticate_request, services_of(request), request)
    request.state.security_context = ctx
    return ctx


ResourceSpec = ResourceRef | Callable[[Request], ResourceRef] | None


def case_from_path(param: str = "case_id") -> Callable[[Request], ResourceRef]:
    """Case resource from a validated path parameter (case id in the URL -> 403 on deny)."""

    def resolve(request: Request) -> ResourceRef:
        try:
            return ResourceRef.case(str(request.path_params.get(param, "")))
        except SecurityTypeError:
            raise ApiError(404, ErrorCode.NOT_FOUND, MSG_NOT_FOUND) from None

    return resolve


def protect(
    operation: ProtectedOperation | str,
    *,
    resource: ResourceSpec = None,
    case_action: CaseAction | None = None,
    hide_existence: bool = False,
    export: bool = False,
) -> Any:
    """Declare and enforce a protected operation on a route (returns ``Depends``).

    Export routes must say so: ``cdr.d3.report.export`` requires ``export=True`` and
    ``export=True`` is only valid with that operation. The tag is checked here, by the
    route guard at start-up, and at run time by ``authorized_export`` (plan Stage 7.5).
    """
    op = parse_operation(operation)
    binding = CASE_BINDING[op]
    if binding is CaseBinding.REQUIRED and (resource is None or case_action is None):
        raise ValueError(f"{op.value} is case-bound: declare a resource and a case_action")
    if resource is None and op not in DEFAULT_RESOURCE_TYPE:
        raise ValueError(f"{op.value}: declare the protected resource")
    if export is not (op in EXPORT_OPERATIONS):
        raise ValueError(f"{op.value}: export=True is required for, and only for, export routes")

    async def dependency(request: Request, response: Response) -> AsyncIterator[SecurityContext]:
        ctx = await _context_for(request)
        if resource is None:
            target = ResourceRef(DEFAULT_RESOURCE_TYPE[op])
        elif isinstance(resource, ResourceRef):
            target = resource
        else:
            target = await run_in_threadpool(resource, request)
        await run_in_threadpool(
            enforce,
            services_of(request),
            ctx,
            op,
            target,
            case_action=case_action,
            hide_existence=hide_existence,
        )
        response.headers["Cache-Control"] = "no-store"
        if export:
            ctx.export_route = True
        token = _current.set(ctx)
        try:
            yield ctx
        finally:
            _current.reset(token)

    setattr(dependency, SECURITY_MARKER, "protected")
    setattr(dependency, OPERATION_MARKER, op)
    setattr(dependency, EXPORT_MARKER, export)
    return Depends(dependency)


async def require_principal(request: Request) -> SecurityContext:
    """Authenticated caller for code that ALSO declares ``protect`` (not a protection itself)."""
    return await _context_for(request)
