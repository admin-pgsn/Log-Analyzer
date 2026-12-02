"""Analyst identity and case-level authorisation.

INTEGRATION REQUIREMENT
-----------------------
This project does not (yet) have an identity provider. The application
therefore depends on two small interfaces:

* ``get_current_analyst``   – who is making the request
* ``CaseAccessPolicy``      – may that analyst read a given case?

In ``AUTH_MODE=development`` (the default) the analyst id is taken from the
``X-Analyst-Id`` request header (falling back to ``DEV_DEFAULT_ANALYST``) and
every case is accessible unless ``DEV_ALLOWED_CASES`` restricts it.
**This is NOT security** – any caller can claim any identity. It exists so the
module can be developed and integrated; responses carry an ``X-Auth-Mode``
header and every audit row records ``auth_mode`` so development activity is
never mistaken for authenticated activity.

In the merged application (``AUTH_MODE=session``) the analyst is the user of the CDR session of the main application, checked
in front of this service (app/cdr/api/session_guard.py puts the session in ``request.state.cdr_claims``); no header is read, so
nobody can claim another identity. Audit rows and responses record ``session``.

For production, set ``AUTH_MODE=production`` and override the dependencies
(``app.dependency_overrides``) with an implementation that validates a token
issued by the real identity provider (Developer 1 / platform team) and checks
case assignments. Until that exists, production mode refuses every request
(HTTP 503) rather than silently allowing access.
"""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import Depends, Header, HTTPException, Request

from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_db


@dataclass(frozen=True)
class Analyst:
    analyst_id: str
    auth_mode: str
    client_ip: str | None = None


def get_current_analyst(
    request: Request,
    x_analyst_id: str | None = Header(default=None, max_length=150),
) -> Analyst:
    settings = get_settings()
    client_ip = request.client.host if request.client else None
    if settings.auth_mode == "session":
        claims = getattr(request.state, "cdr_claims", None)
        if not claims:
            raise HTTPException(status_code=401, detail="CDR session expired. Open CDR Analysis again.")
        return Analyst(analyst_id=str(claims.get("analyst_id") or claims["sub"]), auth_mode="session", client_ip=client_ip)
    if settings.auth_mode == "development":
        analyst_id = (x_analyst_id or settings.dev_default_analyst).strip()
        if not analyst_id:
            raise HTTPException(status_code=401, detail="Analyst identity is required.")
        return Analyst(analyst_id=analyst_id, auth_mode="development", client_ip=client_ip)
    raise HTTPException(
        status_code=503,
        detail=(
            "No identity provider is configured for AUTH_MODE="
            f"{settings.auth_mode!r}. Integrate an authentication provider "
            "before enabling production mode."
        ),
    )


class CaseAccessPolicy:
    """Decides whether an analyst may read a case. Replace for production."""

    def can_access(self, analyst: Analyst, case_id: str) -> bool:
        allowed = get_settings().dev_allowed_cases
        return not allowed or case_id in allowed


def get_case_access_policy() -> CaseAccessPolicy:
    return CaseAccessPolicy()


@dataclass(frozen=True)
class CaseScope:
    analyst: Analyst
    case_id: str


def case_scope(
    request: Request,
    case_id: str,
    analyst: Analyst = Depends(get_current_analyst),
    policy: CaseAccessPolicy = Depends(get_case_access_policy),
    conn=Depends(get_db),
) -> CaseScope:
    """Dependency used by every case-scoped endpoint (``case_id`` is a
    required query parameter). Denied attempts are written to the audit log."""
    case_id = case_id.strip()
    if not case_id or len(case_id) > 100:
        raise HTTPException(status_code=422, detail="A valid case_id is required.")
    if not policy.can_access(analyst, case_id):
        from app.cdr.services import audit_service  # local import avoids a cycle

        audit_service.record(
            conn, analyst, case_id=case_id,
            action_type=audit_service.AuditActions.ACCESS_DENIED,
            resource=request.url.path, outcome="denied",
        )
        raise HTTPException(status_code=403, detail="You are not authorised to access this case.")
    return CaseScope(analyst=analyst, case_id=case_id)
