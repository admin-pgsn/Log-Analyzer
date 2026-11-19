"""Bearer-token authentication and case-level authorization.

Tokens are JWTs issued by an external identity provider (issuance is outside
Developer 1's scope, #3). This module only verifies them:
- signature with AUTH_JWT_ALGORITHM and AUTH_JWT_KEY / AUTH_JWT_KEY_FILE,
- `exp` (required), and `iss` / `aud` when configured,
- subject from AUTH_SUBJECT_CLAIM (required).

Case access comes from the token, because there is no shared cases/permissions table
yet (#22): AUTH_CASE_CLAIM lists the case_ids the caller may use, and the optional
AUTH_ALL_CASES_ROLE (in AUTH_ROLES_CLAIM) grants every case.

AUTH_MODE=disabled (development only; refused when APP_ENV=production) gives an
anonymous principal with access to all cases.
"""

import logging
from dataclasses import dataclass, replace
from functools import lru_cache
from typing import Annotated

import jwt
from sqlalchemy.orm import Session
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.db.session import get_db
from app.core.config import Settings, get_settings

logger = logging.getLogger(__name__)

DISABLED_SUBJECT = "auth-disabled"


@dataclass(frozen=True)
class Principal:
    subject: str
    authenticated: bool
    case_ids: frozenset[str]
    roles: frozenset[str]
    all_cases: bool = False

    def can_access(self, case_id: str) -> bool:
        return self.all_cases or case_id in self.case_ids


class AuthError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def _as_str_set(value: object, claim: str) -> frozenset[str]:
    if value is None:
        return frozenset()
    if isinstance(value, str):
        return frozenset(value.split())
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return frozenset(value)
    raise AuthError(401, "INVALID_TOKEN", f"Claim '{claim}' must be a list of strings.")


@lru_cache(maxsize=4)
def _load_key(key_file: str | None, key: str | None) -> str | None:
    if key_file:
        with open(key_file, encoding="utf-8") as handle:
            return handle.read()
    return key


def verify_token(token: str, settings: Settings) -> Principal:
    key = _load_key(
        str(settings.auth_jwt_key_file) if settings.auth_jwt_key_file else None,
        settings.auth_jwt_key.get_secret_value() if settings.auth_jwt_key else None,
    )
    if not key:
        raise AuthError(503, "AUTH_NOT_CONFIGURED", "Authentication is not configured.")
    try:
        claims = jwt.decode(
            token,
            key,
            algorithms=[settings.auth_jwt_algorithm],
            audience=settings.auth_jwt_audience,
            issuer=settings.auth_jwt_issuer,
            leeway=settings.auth_leeway_seconds,
            options={
                "require": ["exp"],
                "verify_aud": settings.auth_jwt_audience is not None,
                "verify_iss": settings.auth_jwt_issuer is not None,
            },
        )
    except jwt.PyJWTError as exc:
        raise AuthError(401, "INVALID_TOKEN", "The access token is invalid or expired.") from exc

    subject = claims.get(settings.auth_subject_claim)
    if not isinstance(subject, str) or not subject.strip():
        raise AuthError(401, "INVALID_TOKEN", "The access token has no subject.")
    roles = _as_str_set(claims.get(settings.auth_roles_claim), settings.auth_roles_claim)
    return Principal(
        subject=subject,
        authenticated=True,
        case_ids=_as_str_set(claims.get(settings.auth_case_claim), settings.auth_case_claim),
        roles=roles,
        all_cases=bool(settings.auth_all_cases_role) and settings.auth_all_cases_role in roles,
    )


def authenticate_header(authorization: str | None, settings: Settings) -> Principal:
    """Authenticate from a raw Authorization header value. Raises AuthError."""
    if settings.auth_mode == "disabled":
        return Principal(DISABLED_SUBJECT, False, frozenset(), frozenset(), all_cases=True)
    scheme, _, token = (authorization or "").partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        raise AuthError(401, "NOT_AUTHENTICATED", "A bearer access token is required.")
    return verify_token(token.strip(), settings)


_bearer_scheme = HTTPBearer(auto_error=False, description="JWT from the identity provider")


def get_principal(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings)],
    session: Annotated[Session, Depends(get_db)],
    _credentials: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer_scheme)] = None,
) -> Principal:
    """FastAPI dependency for protected endpoints. (`_credentials` only documents the
    bearer scheme in OpenAPI; the raw header is verified below.)

    Case access = the token's cases (or the all-cases role) PLUS database grants in
    `case_access` (cases the caller created in the UI, provisional #22)."""
    try:
        principal = authenticate_header(request.headers.get("authorization"), settings)
    except AuthError as exc:
        headers = {"WWW-Authenticate": "Bearer"} if exc.status_code == 401 else None
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message},
                            headers=headers) from exc
    if principal.authenticated and not principal.all_cases:
        from app.services.case_service import granted_case_ids

        granted = granted_case_ids(session, principal.subject)
        if granted - principal.case_ids:
            principal = replace(principal, case_ids=principal.case_ids | granted)
    return principal


CurrentPrincipal = Annotated[Principal, Depends(get_principal)]


def require_case(principal: Principal, case_id: str) -> None:
    """For a case named by the caller (e.g. upload): 403 if not permitted."""
    if not principal.can_access(case_id):
        raise HTTPException(status.HTTP_403_FORBIDDEN, detail={
            "code": "CASE_FORBIDDEN", "message": "You do not have access to this case."})


def ensure_visible(principal: Principal, case_id: str, what: str) -> None:
    """For existing resources: 404 if not permitted, so existence is not revealed."""
    if not principal.can_access(case_id):
        raise HTTPException(404, detail={"code": "NOT_FOUND", "message": f"{what} not found."})
