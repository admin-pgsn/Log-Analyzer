"""The CDR Analysis screens (three built web apps) served under /cdr-ui on the same address as the rest of the application.

Layout of backend/frontend/cdr-dist: d1/ (import), d2/ (search & analytics), d3/ (location & reports), each a Vite build made with
base /cdr-ui/. They are merged under one prefix, like the gateway of the CDR integration environment did: a page address belongs to
one of them (below), and a file such as /cdr-ui/assets/x.js is looked up in all three.

These pages hold no data and no credential. Every number they show comes through /api/cdr/* with the session cookie
(api/cdr_session.py), so this route needs no login of its own.
"""

import re
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from app.core.config import Settings, get_settings

router = APIRouter(tags=["cdr-ui"], include_in_schema=False)

_APPS = ("d1", "d2", "d3")
_D1_PAGES = re.compile(r"^(upload|import|imports)(/|$)")
_D3_PAGES = re.compile(r"^(cases|towers)(/|$)")

# The pages are shown inside a frame of the Knight Hawk page (same site), and the real base map comes from OpenStreetMap
# (images only; the map's own data requests stay on this site).
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://tile.openstreetmap.org; "
    "font-src 'self'; connect-src 'self' https://tile.openstreetmap.org; worker-src 'self' blob:; child-src 'self' blob:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)


def page_owner(rel: str) -> str:
    if _D1_PAGES.match(rel):
        return "d1"
    if _D3_PAGES.match(rel):
        return "d3"
    return "d2"


def _inside(root: Path, rel: str) -> Path | None:
    """The file `rel` below `root`, or None (missing, a folder, or an attempt to leave `root`)."""
    try:
        base = root.resolve()
        full = (base / rel).resolve()
        if full != base and base not in full.parents:
            return None
        return full if full.is_file() else None
    except (OSError, ValueError):
        return None


def _serve(file: Path, *, immutable: bool) -> FileResponse:
    # Script types are set here, not left to the operating system's tables (a module worker needs text/javascript).
    media = "text/javascript" if file.suffix in (".js", ".mjs") else None
    response = FileResponse(file, media_type=media)
    response.headers["Content-Security-Policy"] = _CSP
    # The general API middleware says no-store for everything; hashed build files may be kept by the browser.
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-cache"
    return response


@router.get("/cdr-ui")
def cdr_ui_redirect() -> RedirectResponse:
    return RedirectResponse("/cdr-ui/", status_code=301)


@router.get("/cdr-ui/{path:path}")
@router.head("/cdr-ui/{path:path}")
def cdr_ui(path: str, request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> Response:
    rel = path.lstrip("/")
    if "\x00" in rel or "\\" in rel:
        raise HTTPException(status_code=400, detail="Bad path")
    dist = settings.cdr_ui_dist
    owner = page_owner(rel)
    if rel:
        for app in (owner, *[a for a in _APPS if a != owner]):
            found = _inside(dist / app, rel)
            if found is not None:
                return _serve(found, immutable=rel.startswith("assets/"))
        if rel.startswith("assets/") or "." in rel.rsplit("/", 1)[-1]:
            raise HTTPException(status_code=404, detail="Not found")
    index = _inside(dist / owner, "index.html")
    if index is None:
        raise HTTPException(status_code=503, detail="The CDR screens are not installed on this server")
    return _serve(index, immutable=False)
