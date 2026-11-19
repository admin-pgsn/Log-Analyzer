"""Request dependencies: authentication (Bearer JWT → Principal) and permission checks."""
from __future__ import annotations

import ipaddress

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import text

from app.ipdr.security.accounts import Principal, load_principal
from app.ipdr.security.tokens import TokenError

_bearer = HTTPBearer(auto_error=False)
_UNAUTHENTICATED = HTTPException(status.HTTP_401_UNAUTHORIZED, "not authenticated",
                                 headers={"WWW-Authenticate": "Bearer"})


def client_ip(request: Request) -> str | None:
    """The peer address when it is an IP (it always is behind uvicorn); None otherwise, never an error."""
    host = request.client.host if request.client else None
    try:
        return str(ipaddress.ip_address(host)) if host else None
    except ValueError:
        return None


def current_principal(request: Request,
                      creds: HTTPAuthorizationCredentials | None = Depends(_bearer)) -> Principal:
    if creds is None or creds.scheme.lower() != "bearer":
        raise _UNAUTHENTICATED
    try:
        info = request.app.state.auth.validate(creds.credentials)
    except TokenError:
        raise _UNAUTHENTICATED from None
    with request.app.state.engine.connect() as conn:
        principal = load_principal(conn, info.user_id, info.issued_at, mfa=info.mfa,
                                   required_roles=request.app.state.settings.mfa_required_roles(),
                                   allowed_cases=None if info.cases is None else frozenset(info.cases))
    if principal is None:
        raise _UNAUTHENTICATED
    return principal


def open_case(conn, case_ref: str, principal: Principal | None = None) -> None:
    """404 unless ``case_ref`` names an open case (data access is always tied to an investigation).

    A token limited by the embedding application to some cases (``principal.allowed_cases``) gets the same 404 for any
    other case: it cannot tell a case it may not open from one that does not exist."""
    if principal is not None and not principal.may_open(case_ref):
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no open case {case_ref!r}")
    status_ = conn.execute(text("SELECT status FROM case_links WHERE case_ref = :c"), {"c": case_ref}).scalar()
    if status_ != "open":
        raise HTTPException(status.HTTP_404_NOT_FOUND, f"no open case {case_ref!r}")


def _mfa_gate(principal: Principal) -> None:
    """SEC-19: permission-protected endpoints need the second factor (or neither enrolled nor required)."""
    if not principal.mfa_ok:
        detail = ("sign in again with your authenticator code" if principal.mfa_enabled
                  else "MFA enrolment required: set up an authenticator first (Security screen, /auth/mfa/enrol)")
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail)


def require(permission: str):
    def check(principal: Principal = Depends(current_principal)) -> Principal:
        _mfa_gate(principal)
        if permission not in principal.permissions:
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing permission: {permission}")
        return principal
    return check


def require_any(*permissions: str):
    """Like ``require`` but satisfied by any one of ``permissions`` (visible in the dependency tree, so the
    SEC-16 route matrix test can read it)."""
    def check(principal: Principal = Depends(current_principal)) -> Principal:
        _mfa_gate(principal)
        if not principal.permissions & set(permissions):
            raise HTTPException(status.HTTP_403_FORBIDDEN, f"missing permission: {' or '.join(permissions)}")
        return principal
    return check
