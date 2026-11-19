"""IPDR embed-token proxy with case sync.

The KH frontend calls GET /api/ipdr/embed-token (requires a valid KH session token).
This endpoint:
1. Calls the IPDR sub-app's /ipdr-ui/api/v1/auth/embed-token in-process via ASGITransport
   (the shared EMBED_SECRET never reaches the browser).
2. Syncs the open KH cases THIS USER MAY OPEN (the same rule as "My cases": assigned team, or station-wide for
   administrators/supervisors, whole organisation for super admins) into IPDR's case_links table so they appear in
   IPDR's Case dropdown without re-entry.
3. Returns an IPDR JWT limited to exactly those cases (claim `cs`, enforced by the IPDR backend on every request)
   plus the iframe URL the browser should use to load IPDR.
"""
from typing import Annotated, Iterator

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, status
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.auth.dependencies import CurrentUser
from app.casemgmt.access import case_condition
from app.casemgmt.enums import WorkflowStatus
from app.casemgmt.models import CaseFamily
from app.core.config import Settings, get_settings
from app.db.models import User
from app.db.session import get_db

router = APIRouter(prefix="/ipdr", tags=["ipdr"])

_CLOSED_STATUSES = {WorkflowStatus.CLOSED, WorkflowStatus.ARCHIVED}


def _to_case_ref(display_id: str) -> str:
    """Map a KH display_id to a valid IPDR case_ref.

    IPDR pattern: ^[A-Za-z0-9][A-Za-z0-9._/-]{2,127}$
    KH pattern:   ^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$
    Both are compatible; KH IDs like 'KH-2026-0001' pass through unchanged.
    """
    clean = "".join(c for c in display_id if c.isalnum() or c in "._/-")
    if not clean or not clean[0].isalnum():
        clean = "KH-" + clean.lstrip("._/-")
    if len(clean) < 3:
        clean = clean.ljust(3, "0")
    return clean[:128]


async def _sync_cases(db: Session, user: User, embed_token: str, main_app) -> list[str]:
    """Best-effort: create any of the user's KH cases that is not yet in IPDR's case_links.
    Returns the open KH case refs the USER may open (never another person's case)."""
    rows = db.execute(
        select(CaseFamily.display_id, CaseFamily.title, CaseFamily.workflow_status).where(case_condition(user))
    ).all()
    if not rows:
        return []

    headers = {"Authorization": f"Bearer {embed_token}"}
    open_rows = [row for row in rows if row.workflow_status not in _CLOSED_STATUSES]
    kh_refs: list[str] = [_to_case_ref(row.display_id) for row in open_rows]
    # Creating the missing cases in IPDR is best-effort; the list of refs the user may open does not depend on it.
    try:
        # Use ASGITransport to call the IPDR sub-app in-process (no network hop).
        transport = httpx.ASGITransport(app=main_app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", headers=headers) as client:
            resp = await client.get("/ipdr-ui/api/v1/cases")
            existing: set[str] = set()
            if resp.status_code == 200:
                existing = {c.get("case_ref", "") for c in resp.json()}
            for row, ref in zip(open_rows, kh_refs):
                if ref not in existing:
                    await client.post("/ipdr-ui/api/v1/cases", json={"case_ref": ref, "title": row.title})
    except Exception:  # noqa: BLE001
        pass

    return kh_refs


@router.get("/embed-token")
async def get_ipdr_embed_token(
    request: Request,
    user: CurrentUser,
    settings: Annotated[Settings, Depends(get_settings)],
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    """Return a short-lived IPDR JWT for the authenticated KH user to load the IPDR iframe.

    Requires a valid KH session. The IPDR_EMBED_SECRET is never sent to the browser.
    Returns 503 when IPDR integration is not configured (IPDR_EMBED_SECRET unset).
    """
    secret = settings.ipdr_embed_secret
    if secret is None:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="IPDR integration is not configured on this server. Set IPDR_EMBED_SECRET in .env.",
        )
    # Call the IPDR sub-app's embed-token endpoint in-process via ASGITransport.
    transport = httpx.ASGITransport(app=request.app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=5.0) as client:
            r = await client.post(
                "/ipdr-ui/api/v1/auth/embed-token",
                json={"secret": secret.get_secret_value()},
            )
    except httpx.TimeoutException:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="IPDR service did not respond in time.",
        )
    except httpx.RequestError:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="IPDR service is unreachable.",
        )

    if r.status_code != 200:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail="IPDR service returned an error.",
        )

    data = r.json()
    embed_token = data.get("access_token", "")

    kh_case_refs: list[str] = []
    try:
        kh_case_refs = await _sync_cases(db, user, embed_token, request.app)
    except Exception:
        # Sync errors must not prevent the embed page from loading, but they must never widen access: the token
        # below is limited to the refs that were found (none, here), not to every case.
        kh_case_refs = []

    # The token that goes to the browser is limited to this user's cases; the unlimited one above never leaves the server.
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", timeout=5.0) as client:
            limited = await client.post(
                "/ipdr-ui/api/v1/auth/embed-token",
                json={"secret": secret.get_secret_value(), "cases": kh_case_refs},
            )
    except httpx.RequestError:
        raise HTTPException(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail="IPDR service is unreachable.")
    if limited.status_code != 200:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="IPDR service returned an error.")
    data = limited.json()

    return {
        "token": data.get("access_token", ""),
        "expiresIn": data.get("expires_in"),
        "url": settings.ipdr_embed_url,
        "khCaseRefs": kh_case_refs,
    }
