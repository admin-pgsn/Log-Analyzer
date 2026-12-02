"""Authentication, user administration, cases, unmask grants and audit endpoints (SEC-06).

SEC-19: login is two steps for users with an authenticator (``/auth/login`` → ``mfa_token``, then
``/auth/login/mfa``); ``/auth/mfa*`` manage enrolment; ``/users/{id}/mfa/reset`` is the administrator reset;
``/audit/checkpoints`` lists the signed ledger checkpoints.

Every endpoint except login requires a Bearer token; every state change is audited in the same
transaction. Error responses never include stack traces or database messages.
"""
from __future__ import annotations

import hmac
import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import text

from app.ipdr.api.deps import client_ip, current_principal, require, require_any
from app.ipdr.security import accounts, audit, checkpoints, mfa
from app.ipdr.security.accounts import AccountError, AuthenticationFailed, Principal
from app.ipdr.security.mfa import MfaError
from app.ipdr.security.passwords import PasswordPolicyError
from app.ipdr.security.tokens import TokenError
from app.ipdr.security.permissions import AUDIT_READ, CASE_MANAGE, UNMASK_APPROVE, UNMASK_REQUEST, USERS_MANAGE

router = APIRouter(prefix="/api/v1")
RoleCode = Literal["viewer", "analyst", "investigator", "supervisor", "admin", "auditor"]


def _fail(exc: Exception) -> HTTPException:
    if isinstance(exc, AccountError):
        return HTTPException(exc.status, str(exc))
    return HTTPException(status.HTTP_400_BAD_REQUEST, str(exc))      # PasswordPolicyError


# ------------------------------------------------------------------ auth
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


class TokenResponse(BaseModel):
    """Either an access token, or (``mfa_required``) a short-lived ``mfa_token`` for the second step."""
    access_token: str | None = None
    token_type: str = "bearer"
    expires_in: int
    username: str
    roles: list[str]
    mfa_required: bool = False
    mfa_token: str | None = None
    mfa_enrolment_required: bool = False      # the role requires MFA but none is enrolled yet


class MfaLogin(BaseModel):
    mfa_token: str = Field(min_length=10, max_length=2000)
    code: str | None = Field(default=None, max_length=16)
    recovery_code: str | None = Field(default=None, max_length=32)


class MfaCode(BaseModel):
    code: str = Field(min_length=6, max_length=16)


class MfaDisable(BaseModel):
    password: str = Field(min_length=1, max_length=256)
    code: str = Field(min_length=6, max_length=16)


class MfaState(BaseModel):
    enabled: bool
    verified: bool
    required: bool


class PrincipalOut(BaseModel):
    user_id: int
    username: str
    full_name: str
    roles: list[str]
    permissions: list[str]
    mfa: MfaState | None = None
    masking: bool = True          # E10: false when the server shows identities without unmask grants


def _mfa_fail(exc: MfaError) -> HTTPException:
    return HTTPException(exc.status, str(exc))


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


@router.post("/auth/login", response_model=TokenResponse, tags=["auth"])
def login(body: LoginRequest, request: Request) -> TokenResponse:
    s = request.app.state.settings
    try:
        p = accounts.authenticate(request.app.state.engine, body.username, body.password, client_ip=client_ip(request),
                                  max_failures=s.LOGIN_MAX_FAILURES, lock_minutes=s.LOGIN_LOCK_MINUTES)
    except AuthenticationFailed:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid credentials or account locked") from None
    if p.mfa_enabled:
        token, ttl = request.app.state.auth.issue(p.user_id, purpose="mfa")
        return TokenResponse(expires_in=ttl, username=p.username, roles=sorted(p.roles), mfa_required=True,
                             mfa_token=token)
    token, ttl = request.app.state.auth.issue(p.user_id)
    return TokenResponse(access_token=token, expires_in=ttl, username=p.username, roles=sorted(p.roles),
                         mfa_enrolment_required=bool(p.roles & s.mfa_required_roles()))


class EmbedTokenRequest(BaseModel):
    secret: str = Field(min_length=1, max_length=256)
    # The embedding application (it holds the secret) names the cases this person may open; the token is then limited
    # to them everywhere (open_case, case list, uploads, grants, exports). Absent = not limited (the embedder's own use).
    cases: list[str] | None = Field(default=None, max_length=5000)


@router.post("/auth/embed-token", response_model=TokenResponse, include_in_schema=False, tags=["auth"])
def embed_token(body: EmbedTokenRequest, request: Request) -> TokenResponse:
    """Issue a token for the main application iframe integration.

    Requires the EMBED_SECRET shared secret. Returns a full access token for the first
    active user so the iframe can operate without its own login screen.
    """
    s = request.app.state.settings
    configured = s.embed_secret()
    if not configured or not hmac.compare_digest(body.secret.encode(), configured.encode()):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "invalid embed secret")
    with request.app.state.engine.connect() as conn:
        u = conn.execute(text(
            "SELECT u.id, u.username, "
            "coalesce(array_agg(r.code ORDER BY r.code) FILTER (WHERE r.code IS NOT NULL), '{}') AS roles "
            "FROM app_user u "
            "LEFT JOIN user_role ur ON ur.user_id = u.id "
            "LEFT JOIN app_role r ON r.id = ur.role_id "
            "WHERE u.is_active = TRUE "
            "GROUP BY u.id ORDER BY (u.username = 'kh.embed') DESC, u.id LIMIT 1"
        )).first()
        if u is None:
            raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "no active user available for embed")
    token, ttl = request.app.state.auth.issue(u.id, cases=body.cases)
    return TokenResponse(access_token=token, expires_in=ttl, username=u.username, roles=list(u.roles))


@router.post("/auth/login/mfa", response_model=TokenResponse, tags=["auth"])
def login_mfa(body: MfaLogin, request: Request) -> TokenResponse:
    """Second step: the ``mfa_token`` from ``/auth/login`` plus a current code or a one-time recovery code."""
    s = request.app.state.settings
    if bool(body.code) == bool(body.recovery_code):
        raise HTTPException(422, "send exactly one of code or recovery_code")
    try:
        info = request.app.state.auth.validate(body.mfa_token, purpose="mfa")
    except TokenError:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "the sign-in step expired; enter your password again") from None
    try:
        p = accounts.authenticate_second_factor(request.app.state.engine, info.user_id, code=body.code,
                                                recovery_code=body.recovery_code, key_path=s.MFA_KEY,
                                                client_ip=client_ip(request), max_failures=s.LOGIN_MAX_FAILURES,
                                                lock_minutes=s.LOGIN_LOCK_MINUTES)
    except AuthenticationFailed:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "invalid code or account locked") from None
    token, ttl = request.app.state.auth.issue(p.user_id, mfa=True)
    return TokenResponse(access_token=token, expires_in=ttl, username=p.username, roles=sorted(p.roles))


@router.get("/auth/me", response_model=PrincipalOut, tags=["auth"])
def me(request: Request, p: Principal = Depends(current_principal)) -> PrincipalOut:
    return PrincipalOut(user_id=p.user_id, username=p.username, full_name=p.full_name, roles=sorted(p.roles),
                        permissions=sorted(p.permissions),
                        mfa=MfaState(enabled=p.mfa_enabled, verified=p.mfa_verified, required=p.mfa_required),
                        masking=request.app.state.settings.MASKING_ENABLED)


@router.get("/auth/mfa", tags=["auth"])
def mfa_status(request: Request, p: Principal = Depends(current_principal)):
    with request.app.state.engine.connect() as conn:
        return {**mfa.status(conn, p.user_id), "required": p.mfa_required, "verified": p.mfa_verified}


@router.post("/auth/mfa/enrol", tags=["auth"])
def mfa_enrol(request: Request, p: Principal = Depends(current_principal)):
    """Start enrolment: returns the secret and an otpauth:// URI once. Confirm with ``/auth/mfa/confirm``."""
    s = request.app.state.settings
    try:
        with request.app.state.engine.begin() as conn:
            return mfa.begin(conn, p.actor, p.user_id, p.username, key_path=s.MFA_KEY, issuer=s.MFA_ISSUER,
                             client_ip=client_ip(request))
    except MfaError as exc:
        raise _mfa_fail(exc) from None


@router.post("/auth/mfa/confirm", tags=["auth"])
def mfa_confirm(body: MfaCode, request: Request, p: Principal = Depends(current_principal)):
    """Enable MFA with one code; returns the recovery codes (shown once) and a new token with MFA verified."""
    s = request.app.state.settings
    try:
        with request.app.state.engine.begin() as conn:
            codes = mfa.confirm(conn, p.actor, p.user_id, p.username, body.code, key_path=s.MFA_KEY,
                                client_ip=client_ip(request))
    except MfaError as exc:
        raise _mfa_fail(exc) from None
    if codes is None:                                   # the audited denial is committed at this point
        raise HTTPException(status.HTTP_403_FORBIDDEN,
                            "the code does not match; check the device clock and try the current code")
    token, ttl = request.app.state.auth.issue(p.user_id, mfa=True)
    return {"recovery_codes": codes, "access_token": token, "token_type": "bearer", "expires_in": ttl}


@router.post("/auth/mfa/disable", status_code=204, tags=["auth"])
def mfa_disable(body: MfaDisable, request: Request, p: Principal = Depends(current_principal)) -> Response:
    s = request.app.state.settings
    try:
        with request.app.state.engine.begin() as conn:
            done = mfa.disable(conn, p.actor, p.user_id, p.username, body.password, body.code, key_path=s.MFA_KEY,
                               client_ip=client_ip(request))
    except MfaError as exc:
        raise _mfa_fail(exc) from None
    if not done:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "password or code is wrong")
    return Response(status_code=204)


@router.post("/auth/password", status_code=204, tags=["auth"])
def change_password(body: PasswordChange, request: Request, p: Principal = Depends(current_principal)) -> Response:
    try:
        accounts.change_password(request.app.state.engine, p, body.current_password, body.new_password,
                                 client_ip=client_ip(request))
    except (AccountError, PasswordPolicyError) as exc:
        raise _fail(exc) from None
    return Response(status_code=204)


# ------------------------------------------------------------------ users (admin)
class UserCreate(BaseModel):
    username: str = Field(pattern=r"^[a-z0-9._-]{3,64}$")
    full_name: str = Field(min_length=1, max_length=200)
    password: str = Field(min_length=1, max_length=256)
    roles: list[RoleCode] = Field(min_length=1)


class UserUpdate(BaseModel):
    is_active: bool | None = None
    roles: list[RoleCode] | None = None


class UserOut(BaseModel):
    id: int
    username: str
    full_name: str
    is_active: bool
    roles: list[str]
    last_login_at: datetime | None
    locked_until: datetime | None


@router.get("/users", response_model=list[UserOut], tags=["users"])
def list_users(request: Request, p: Principal = Depends(require(USERS_MANAGE))):
    with request.app.state.engine.connect() as conn:
        return accounts.list_users(conn)


@router.post("/users", response_model=dict, status_code=201, tags=["users"])
def create_user(body: UserCreate, request: Request, p: Principal = Depends(require(USERS_MANAGE))):
    try:
        with request.app.state.engine.begin() as conn:
            uid = accounts.create_user(conn, p.actor, username=body.username, full_name=body.full_name,
                                       password=body.password, roles=body.roles, client_ip=client_ip(request))
    except (AccountError, PasswordPolicyError) as exc:
        raise _fail(exc) from None
    return {"id": uid, "username": body.username}


@router.patch("/users/{user_id}", status_code=204, tags=["users"])
def update_user(user_id: int, body: UserUpdate, request: Request, p: Principal = Depends(require(USERS_MANAGE))):
    try:
        with request.app.state.engine.begin() as conn:
            accounts.update_user(conn, p.actor, user_id, is_active=body.is_active, roles=body.roles,
                                 client_ip=client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None
    return Response(status_code=204)


@router.post("/users/{user_id}/mfa/reset", status_code=204, tags=["users"])
def reset_user_mfa(user_id: int, request: Request, p: Principal = Depends(require(USERS_MANAGE))) -> Response:
    """Administrator reset for a lost authenticator (audited; not for one's own account)."""
    try:
        with request.app.state.engine.begin() as conn:
            mfa.reset(conn, p.actor, user_id, client_ip=client_ip(request))
    except MfaError as exc:
        raise _mfa_fail(exc) from None
    return Response(status_code=204)


# ------------------------------------------------------------------ cases
class CaseCreate(BaseModel):
    case_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._/-]{2,127}$")
    title: str = Field(min_length=1, max_length=300)


@router.post("/cases", status_code=201, tags=["cases"])
def create_case(body: CaseCreate, request: Request, p: Principal = Depends(require(CASE_MANAGE))):
    if not p.may_open(body.case_ref):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "you cannot open this case")
    try:
        with request.app.state.engine.begin() as conn:
            accounts.create_case(conn, p, body.case_ref, body.title, client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None
    return {"case_ref": body.case_ref, "status": "open"}


@router.get("/cases", tags=["cases"])
def list_cases(request: Request, p: Principal = Depends(require_any(CASE_MANAGE, UNMASK_APPROVE))):
    with request.app.state.engine.connect() as conn:
        rows = accounts.list_cases(conn)
    return [r for r in rows if p.may_open(r["case_ref"])]


@router.post("/cases/{case_ref}/close", status_code=204, tags=["cases"])
def close_case(case_ref: str, request: Request, p: Principal = Depends(require(CASE_MANAGE))):
    if not p.may_open(case_ref):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no open case {case_ref!r}")
    try:
        with request.app.state.engine.begin() as conn:
            accounts.close_case(conn, p, case_ref, client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None
    return Response(status_code=204)


# ------------------------------------------------------------------ unmask grants
class GrantRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    justification: str = Field(min_length=20, max_length=2000)
    minutes: int = Field(default=60, ge=1, le=1440)


@router.post("/unmask-grants", status_code=201, tags=["unmask"])
def request_grant(body: GrantRequest, request: Request, p: Principal = Depends(require(UNMASK_REQUEST))):
    s = request.app.state.settings
    if not p.may_open(body.case_ref):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no open case {body.case_ref!r}")
    try:
        with request.app.state.engine.begin() as conn:
            return accounts.request_grant(conn, p, body.case_ref, body.justification, body.minutes,
                                          max_minutes=s.UNMASK_MAX_MINUTES,
                                          approval_required=s.UNMASK_REQUIRES_APPROVAL, client_ip=client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None


def _grant_case_allowed(conn, p: Principal, grant_id: uuid.UUID) -> None:
    """A case-limited token may only act on grants of its own cases (the same 404 as for a grant that does not exist)."""
    if p.allowed_cases is None:
        return
    ref = conn.execute(text("SELECT c.case_ref FROM unmask_grants g JOIN case_links c ON c.id = g.case_id "
                            "WHERE g.id = :g"), {"g": grant_id}).scalar()
    if ref is not None and not p.may_open(ref):
        raise AccountError(f"no unmask grant {grant_id}", 404)


@router.post("/unmask-grants/{grant_id}/approve", status_code=204, tags=["unmask"])
def approve_grant(grant_id: uuid.UUID, request: Request, p: Principal = Depends(require(UNMASK_APPROVE))):
    try:
        with request.app.state.engine.begin() as conn:
            _grant_case_allowed(conn, p, grant_id)
            accounts.approve_grant(conn, p, grant_id, client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None
    return Response(status_code=204)


@router.post("/unmask-grants/{grant_id}/revoke", status_code=204, tags=["unmask"])
def revoke_grant(grant_id: uuid.UUID, request: Request, p: Principal = Depends(require(UNMASK_REQUEST))):
    try:
        with request.app.state.engine.begin() as conn:
            _grant_case_allowed(conn, p, grant_id)
            accounts.revoke_grant(conn, p, grant_id, may_revoke_others=UNMASK_APPROVE in p.permissions,
                                  client_ip=client_ip(request))
    except AccountError as exc:
        raise _fail(exc) from None
    return Response(status_code=204)


@router.get("/unmask-grants", tags=["unmask"])
def list_grants(request: Request, p: Principal = Depends(require(UNMASK_REQUEST))):
    with request.app.state.engine.connect() as conn:
        rows = accounts.list_grants(conn, None if UNMASK_APPROVE in p.permissions else p.user_id)
    return [r for r in rows if p.may_open(r["case_ref"])]


# ------------------------------------------------------------------ audit
@router.get("/audit", tags=["audit"])
def read_audit(request: Request, limit: int = Query(100, ge=1, le=1000), before_seq: int | None = Query(None, ge=1),
               action: str | None = Query(None, max_length=64), p: Principal = Depends(require(AUDIT_READ))):
    with request.app.state.engine.begin() as conn:
        rows = conn.execute(text(
            "SELECT seq, occurred_at, actor_user_id, actor_username, action, target_type, target_ref, case_ref, "
            "justification, host(client_ip) AS client_ip, outcome, details, prev_hash, hash FROM audit_ledger "
            "WHERE (CAST(:b AS bigint) IS NULL OR seq < :b) AND (CAST(:a AS text) IS NULL OR action = :a) "
            "ORDER BY seq DESC LIMIT :n"), {"b": before_seq, "a": action, "n": limit}).all()
        audit.append(conn, p.actor, "audit.read", client_ip=client_ip(request),
                     details={"limit": limit, "before_seq": before_seq, "action": action, "returned": len(rows)})
    return [dict(r._mapping) for r in rows]


@router.get("/audit/verify", tags=["audit"])
def verify_audit(request: Request, p: Principal = Depends(require(AUDIT_READ))):
    with request.app.state.engine.begin() as conn:
        result = audit.verify(conn)
        audit.append(conn, p.actor, "audit.verify", client_ip=client_ip(request),
                     outcome="success" if result.valid else "error",
                     details={"valid": result.valid, "entries": result.entries})
    return {"valid": result.valid, "entries": result.entries, "head_hash": result.head_hash,
            "first_break": result.first_break}


@router.get("/audit/checkpoints", tags=["audit"])
def list_checkpoints(request: Request, p: Principal = Depends(require(AUDIT_READ))):
    """Signed ledger checkpoints (SEC-19) with their verification against the current ledger."""
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        result = checkpoints.verify_all(conn, s.CHECKPOINT_DIR, s.CHECKPOINT_KEY)
        audit.append(conn, p.actor, "audit.checkpoints_read", client_ip=client_ip(request),
                     details={"checkpoints": len(result["checkpoints"]), "valid": result["valid"]})
    return result
