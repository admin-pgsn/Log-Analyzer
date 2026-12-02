"""The CDR session: a signed cookie, one per user and case, that the proxy turns into each sidecar's own credential.

The browser never holds a credential for a sidecar. The cookie says who the user is and which case is open; the sidecars see only
what the session guard puts on the request (app/cdr/api/session_guard.py), so a case cannot be switched by editing a request.
"""

import datetime as dt
import uuid

import jwt

from app.core.config import Settings

COOKIE_NAME = "cdr_session"
# Readable by the CDR pages (the shell and the import/analytics screens read the open case from it). It carries no credential.
CASE_COOKIE_NAME = "cdr_it_case"
PURPOSE = "cdr_session"
ALGORITHM = "HS256"

# What each KH role may do in the CDR sidecars. A viewer reads; the others analyse. Tower lists are changed by two different people:
# an investigator imports one, a supervisor (or above) releases it; nobody holds both rights.
_D3_TAG = {
    "viewer": "viewer",
    "analyst": "analyst",
    "sub_investigator": "analyst",
    "investigator": "importer",
    "supervisor": "releaser",
    "administrator": "releaser",
    "super_admin": "releaser",
}


def d3_tag(role: str) -> str:
    return _D3_TAG.get(role, "viewer")


def can_write(role: str) -> bool:
    return role != "viewer" and role in _D3_TAG


def make_session(settings: Settings, *, username: str, role: str, case_id: str) -> tuple[str, int]:
    """(cookie value, lifetime in seconds)."""
    lifetime = settings.cdr_session_hours * 3600
    now = dt.datetime.now(dt.UTC)
    payload = {
        "purpose": PURPOSE,
        "sub": username,
        "analyst_id": username,  # what the search & analytics audit trail records as the analyst
        "role": role,
        "case_id": case_id,
        "iat": now,
        "exp": now + dt.timedelta(seconds=lifetime),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.jwt_secret.get_secret_value(), algorithm=ALGORITHM), lifetime


def read_session(settings: Settings, token: str | None) -> dict | None:
    """The claims of a valid, unexpired CDR session; None for anything else (including a normal login token)."""
    if not token:
        return None
    try:
        claims = jwt.decode(
            token,
            settings.jwt_secret.get_secret_value(),
            algorithms=[ALGORITHM],  # never accept "none" or another algorithm
            options={"require": ["exp", "iat", "sub", "case_id"]},
        )
    except jwt.PyJWTError:
        return None
    if claims.get("purpose") != PURPOSE or not isinstance(claims.get("case_id"), str) or not claims["case_id"]:
        return None
    return claims
