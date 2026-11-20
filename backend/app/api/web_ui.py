"""The Knight Hawk web pages (the built React app, frontend/dist) served by this application itself.

Used when the whole application runs as ONE service (for example one Azure App Service): there is no separate web server in front.
With the Docker Compose setup, Caddy serves these pages and this route is never reached (the folder is not in the backend image
unless it was copied there, see Dockerfile.single).

The app routes its own pages in the browser (React Router), so every address that is not a file gets index.html. The API
(/api/*), the CDR screens (/cdr-ui) and the IPDR screens (/ipdr-ui) are matched by routes and mounts declared before this one.
The headers are the ones deploy/Caddyfile gives the pages.
"""

from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, Response

from app.core.config import Settings, get_settings

router = APIRouter(tags=["web-ui"], include_in_schema=False)

# Same as deploy/Caddyfile (the pages hold no data; everything shown comes through /api/* after logging in).
_PAGE_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "img-src 'self' data:; font-src 'self' https://fonts.gstatic.com; connect-src 'self'; frame-src 'self'; "
        "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
    ),
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Cross-Origin-Opener-Policy": "same-origin",
}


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
    media = "text/javascript" if file.suffix in (".js", ".mjs") else None
    response = FileResponse(file, media_type=media)
    response.headers.update(_PAGE_HEADERS)
    # The general API middleware says no-store for everything; hashed build files (assets/) may be kept by the browser.
    response.headers["Cache-Control"] = "public, max-age=31536000, immutable" if immutable else "no-cache"
    return response


@router.get("/{path:path}")
@router.head("/{path:path}")
def web_ui(path: str, settings: Annotated[Settings, Depends(get_settings)]) -> Response:
    rel = path.lstrip("/")
    if "\x00" in rel or "\\" in rel:
        raise HTTPException(status_code=400, detail="Bad path")
    # A wrong API address answers 404, never the web page. (The API and the two embedded screens are matched before this route.)
    if rel == "api" or rel.startswith(("api/", "cdr-ui/", "ipdr-ui/")):
        raise HTTPException(status_code=404, detail="Not found")
    if any(part.startswith(".") for part in rel.split("/")):
        raise HTTPException(status_code=404, detail="Not found")  # hidden files and folders are never served
    dist = settings.web_ui_dist
    if rel:
        found = _inside(dist, rel)
        if found is not None:
            return _serve(found, immutable=rel.startswith("assets/"))
        if rel.startswith("assets/") or "." in rel.rsplit("/", 1)[-1]:
            raise HTTPException(status_code=404, detail="Not found")
    index = _inside(dist, "index.html")
    if index is None:
        raise HTTPException(status_code=404, detail="Not found")
    return _serve(index, immutable=False)
