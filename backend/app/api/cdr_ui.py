"""The CDR Analysis screens (one web application) served under /cdr-ui on the same address as the rest of the application.

frontend/cdr-dist holds one Vite build made with base /cdr-ui/ (sources: the cdr-* folders of frontend/src, page frontend/cdr.html; build: `npm run build:cdr` in frontend/): index.html, assets/ and the shared shell files.
The application routes its own pages in the browser (React Router), so every page address below /cdr-ui/ that is not a file gets
index.html; a file such as /cdr-ui/assets/x.js is served as it is.

These pages hold no data and no credential. Every number they show comes through /api/cdr/* with the session cookie
(api/cdr_session.py), so this route needs no login of its own.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from app.core.config import Settings, get_settings

router = APIRouter(tags=["cdr-ui"], include_in_schema=False)


# The pages are shown inside a frame of the Knight Hawk page (same site), and the real base map comes from OpenStreetMap
# (images only; the map's own data requests stay on this site).
_CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob: https://tile.openstreetmap.org; "
    "font-src 'self'; connect-src 'self' https://tile.openstreetmap.org; worker-src 'self' blob:; child-src 'self' blob:; "
    "object-src 'none'; base-uri 'self'; form-action 'self'; frame-ancestors 'self'"
)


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
    if any(part.startswith(".") for part in rel.split("/")):
        raise HTTPException(status_code=404, detail="Not found")  # hidden files and folders (build leftovers) are never served
    dist = settings.cdr_ui_dist
    if rel:
        found = _inside(dist, rel)
        if found is not None:
            return _serve(found, immutable=rel.startswith("assets/"))
        if rel.startswith("assets/") or "." in rel.rsplit("/", 1)[-1]:
            raise HTTPException(status_code=404, detail="Not found")
    index = _inside(dist, "index.html")
    if index is None:
        raise HTTPException(status_code=503, detail="The CDR screens are not installed on this server")
    return _serve(index, immutable=False)
