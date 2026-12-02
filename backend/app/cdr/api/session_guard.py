"""Who may call the CDR services, and for which case.

These checks used to live in the forwarding proxy (app/api/cdr_proxy.py), the only door to services that "trust whatever reaches
them". They are the same checks, now in front of the in-process CDR application:

* every call needs a valid `cdr_session` cookie (app/api/cdr_session.py); the browser's own Authorization / X-Analyst-Id headers
  mean nothing;
* the case in the session is the only case a call may touch: a case in the query string or in a JSON body that differs is refused
  with 403;
* a viewer may read, not change anything.

`CdrSessionMiddleware` runs them BEFORE the request body is read: FastAPI parses (and spools to disk) a multipart upload before any
dependency runs, so a dependency would be too late to turn away a viewer or a stranger. On success the session's claims are put
in the request's state (`request.state.cdr_claims`), where the services' own authentication takes the caller from.
"""

import json

from fastapi import HTTPException, Request, status
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.cdr_host.session import COOKIE_NAME, read_session
from app.core.config import get_settings

WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
MAX_JSON_CHECK = 2 * 1024 * 1024  # a JSON body is read (to check its case) only up to this size


def forbidden(detail: str = "This call is outside the case that is open") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def clean_path(path: str) -> str:
    """The path after the route prefix. Refuses anything that could climb out of it or smuggle a second request."""
    segments = path.split("/")
    if any(s in ("..", ".") or "\\" in s or "\x00" in s or "%" in s for s in segments) or any(ord(c) < 32 for c in path):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid path")
    return path


def query_case_guard(request: Request, claims: dict) -> None:
    """A case named in the query string must be the open case (any spelling of the parameter)."""
    for key, value in request.query_params.multi_items():
        if key.lower() in ("case_id", "caseid", "case") and value != claims["case_id"]:
            raise forbidden()


async def json_case_guard(request: Request, claims: dict) -> bytes | None:
    """A JSON body that names a case (case_id at any depth) must name the open case.

    Returns the body that was read (so the caller can pass the same bytes on), or None when there was nothing to check."""
    if request.method not in WRITE_METHODS or "json" not in request.headers.get("content-type", "").lower():
        return None
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > MAX_JSON_CHECK:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="JSON body too large or of unknown size")
    raw = await request.body()  # cached by Starlette
    try:
        data = json.loads(raw or b"null")
    except ValueError:
        return raw  # not JSON after all: the service will refuse it

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and key.lower() in ("case_id", "caseid") and isinstance(value, str) and value != claims["case_id"]:
                    raise forbidden()
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)
    return raw


def read_only_guard(request: Request, claims: dict, path: str = "") -> None:
    # "verify-integrity" re-hashes a stored file and records the check: it changes no case data, so a viewer may run it.
    if request.method in WRITE_METHODS and claims.get("role", "viewer") == "viewer" and not path.endswith("/verify-integrity"):
        raise forbidden("Your role is read-only in CDR Analysis")


def route_path(scope: Scope) -> str:
    """The path below the place the application is mounted (without the leading slash).

    Starlette versions differ on whether a mounted application sees the full path or the one below its mount: handle both."""
    path = scope.get("path", "")
    root = scope.get("root_path", "")
    if root and path.startswith(root):
        path = path[len(root):]
    return path.lstrip("/")


def session_claims(scope: Scope) -> dict:
    """The claims of the valid CDR session of this request, or an HTTPException 401. (Cookie header only: no body is touched.)"""
    request = Request(scope)
    claims = read_session(get_settings(), request.cookies.get(COOKIE_NAME))
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="CDR session expired. Open CDR Analysis again.")
    return claims


class CdrSessionMiddleware:
    """`read_only`: a viewer may not change anything (False for the location part, whose own token carries the role: some of its
    POSTs only read). `on_session(scope, claims)`: called once the generic checks pass, may raise HTTPException and may change the
    scope (the location part checks its URLs and puts its own credential in the request)."""

    def __init__(self, app: ASGIApp, *, read_only: bool = True, on_session=None) -> None:
        self.app = app
        self.read_only = read_only
        self.on_session = on_session

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        request = Request(scope, receive)
        body: bytes | None = None
        try:
            claims = session_claims(scope)
            path = clean_path(route_path(scope))
            if self.read_only:
                read_only_guard(request, claims, path)
            query_case_guard(request, claims)
            body = await json_case_guard(request, claims)
            if self.on_session is not None:
                result = self.on_session(scope, claims)
                if hasattr(result, "__await__"):
                    await result
        except HTTPException as exc:
            await JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=exc.headers)(scope, receive, send)
            return
        scope.setdefault("state", {})["cdr_claims"] = claims
        if body is None:
            await self.app(scope, receive, send)
            return

        sent = False

        async def replay() -> dict:
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": body, "more_body": False}
            return await receive()  # after the body: disconnect events

        await self.app(scope, replay, send)
