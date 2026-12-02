"""CDR Analysis session bridge.

The Knight Hawk page "CDR Analysis" calls GET /api/cdr/session?case_id=... with the user's normal login. This endpoint checks that the
user may see that case, then sets the HttpOnly cookie `cdr_session` (one user, one case). The CDR screens (served under /cdr-ui) run
inside that session; the CDR session guard (app/cdr/api/session_guard.py) turns it into the analyst of each request. No credential is ever sent to the browser.
"""

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.access import AccessContext
from app.auth.dependencies import CurrentUser, get_access_context
from app.cases.queries import get_visible_case
from app.casemgmt.access import case_condition
from app.casemgmt.enums import WorkflowStatus
from app.casemgmt.models import CaseFamily
from app.cdr.api.routes import analytics_info
from app.cdr.api.session_guard import clean_path, forbidden
from app.cdr_host.session import CASE_COOKIE_NAME, COOKIE_NAME, make_session, read_session
from app.cdr_host.provisioner import PARTS
from app.core.config import Settings, get_settings
from app.db.models import User
from app.db.session import get_db

log = logging.getLogger("cdr.session")

router = APIRouter(prefix="/cdr", tags=["cdr"])

_CLOSED_STATUSES = {WorkflowStatus.CLOSED, WorkflowStatus.ARCHIVED}

# Same text for "does not exist" and "not yours" (the application never tells the two apart).
_NO_CASE = "You cannot open CDR Analysis for this case"


def _may_open_case(db: Session, user: User, access: AccessContext, case_id: str) -> bool:
    """A case of the Case Management register that the user may open, or a case of the judgments database they may see."""
    if get_visible_case(db, access, case_id) is not None:
        return True
    try:
        family = db.scalars(select(CaseFamily).where(CaseFamily.display_id == case_id, case_condition(user))).first()
    except Exception:  # noqa: BLE001 - whatever goes wrong while checking, the answer is "no"
        log.exception("CDR case check failed")
        return False
    # Like IPDR Analysis, only an open case of the register: a closed or archived one is not offered and not opened.
    return isinstance(family, CaseFamily) and family.workflow_status not in _CLOSED_STATUSES


def _secure(request: Request) -> bool:
    return request.url.scheme == "https" or request.headers.get("x-forwarded-proto", "") == "https"


@router.get("/session")
def open_session(
    case_id: str,
    request: Request,
    response: Response,
    user: CurrentUser,
    access: Annotated[AccessContext, Depends(get_access_context)],
    db: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> dict:
    case_id = case_id.strip()
    if not case_id or len(case_id) > 64 or not _may_open_case(db, user, access, case_id):
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=_NO_CASE)
    cookie, lifetime = make_session(settings, username=user.username, role=str(user.org_role or "viewer"), case_id=case_id)
    secure = _secure(request)
    response.set_cookie(COOKIE_NAME, cookie, max_age=lifetime, path="/", httponly=True, samesite="lax", secure=secure)
    response.set_cookie(CASE_COOKIE_NAME, case_id, max_age=lifetime, path="/", httponly=False, samesite="lax", secure=secure)
    # Only what the page may show: never a token, a key or a service address.
    return {"case_id": case_id, "expires_in": lifetime}


@router.get("/shell/session")
def shell_session(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """For the CDR screens' common header (they run inside the session cookie): who is signed in and which case is open."""
    claims = read_session(settings, request.cookies.get(COOKIE_NAME))
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="CDR session expired")
    india = settings.cdr_profile == "india"
    return {
        "user": claims["sub"],
        "cases": [claims["case_id"]],  # switching case is done on the Knight Hawk page, which opens a new session
        "case": claims["case_id"],
        "profile": {
            "msisdn": "in-msisdn.v1" if india else "np-msisdn.v1",
            "timezone": "Asia/Kolkata" if india else "Asia/Kathmandu",
            "d3_tower_profile": settings.cdr_profile,
            "map_mode": "india-synthetic" if india else "nepal",
        },
        "auto": True,
    }


@router.post("/shell/logout")
def shell_logout(response: Response) -> dict:
    response.delete_cookie(COOKIE_NAME, path="/")
    response.delete_cookie(CASE_COOKIE_NAME, path="/")
    return {"ok": True}


@router.get("/status")
def cdr_status(request: Request, _user: CurrentUser, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    """Is CDR Analysis ready? (The CDR page shows a start-up message instead of an error while it is not.)"""
    provisioner = getattr(request.app.state, "cdr_provisioner", None)
    if provisioner is None:  # not managed here (development, tests): nothing is prepared by this application
        return {"managed": False, "provisioned": True, "error": None, "services": {name: True for name in PARTS}}
    return {"managed": True, **provisioner.status()}


# --- search & analytics: its health and country profile. Answered here, behind the CDR session (they were forwarded to the service).
_D2_ROOT_ALLOWED = {"health", "api/profile"}


@router.api_route("/proxy/d2-root/{path:path}", methods=["GET", "HEAD"])
async def search_info(path: str, request: Request, settings: Annotated[Settings, Depends(get_settings)]):
    if read_session(settings, request.cookies.get(COOKIE_NAME)) is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="CDR session expired. Open CDR Analysis again.")
    path = clean_path(path)
    if path not in _D2_ROOT_ALLOWED:
        raise forbidden("Not available")
    return await run_in_threadpool(analytics_info.health_check if path == "health" else analytics_info.country_profile)
