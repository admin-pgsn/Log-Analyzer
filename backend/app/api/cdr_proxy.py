"""The only way the browser reaches the three CDR services (D1 import, D2 search & analytics, D3 location & reports).

The services listen on 127.0.0.1 inside the server and trust whatever reaches them, so everything they trust is decided here:

* every call needs a valid `cdr_session` cookie (api/cdr_session.py); the browser's own Authorization / X-Analyst-Id headers are
  thrown away and replaced by the credential this module builds from the session;
* the case in the session is the only case a call may touch: a case in the URL, the query string or a JSON body that differs is
  refused with 403, and each service's credential names that one case;
* a viewer may read, not change anything.

Routes (all under /api/cdr):
  /proxy/d1/{path}        -> D1  /{path}                    (the import screens)
  /proxy/d2/{path}        -> D2  /api/cdr/{path}            (search & analytics)
  /proxy/d2-root/{path}   -> D2  /{path}   (only health and profile)
  /cases/{case}/{path}    -> D3  /api/cdr/cases/{case}/{path}
  /d3/..  /towers..  /evidence..  -> D3 at the same path
"""

import asyncio
import json
import logging
import time
from typing import Annotated
from urllib.parse import quote

import httpx
import jwt
from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from starlette.background import BackgroundTask

from app.cdr_host.keys import D1_JWT_AUDIENCE, D1_JWT_ISSUER, LABEL_D1_JWT, LABEL_INTERNAL, derive
from app.cdr_host.session import COOKIE_NAME, d3_tag, read_session
from app.core.config import Settings, get_settings

log = logging.getLogger("cdr.proxy")

router = APIRouter(prefix="/cdr", tags=["cdr-proxy"])

_WRITE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}
_ALL_METHODS = ["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE"]
# Never forwarded to a service: connection handling, the browser's credentials and anything a client could use to pose as another user.
_DROP_REQUEST = {
    "host", "connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding", "upgrade",
    "cookie", "authorization", "x-analyst-id", "x-it-internal", "x-forwarded-for", "x-forwarded-host", "x-forwarded-proto", "forwarded",
    "accept-encoding",  # the web server compresses for the browser; the services answer plain
}
_DROP_RESPONSE = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailer", "transfer-encoding",
                  "upgrade", "set-cookie", "server", "date"}
_MAX_JSON_CHECK = 2 * 1024 * 1024  # a JSON body is read (to check its case) only up to this size
_D2_ROOT_ALLOWED = {"health", "api/profile"}
_D3_ROOTS = ("d3", "towers", "evidence")


# --- session ------------------------------------------------------------------------------------------------------------
def cdr_claims(request: Request, settings: Annotated[Settings, Depends(get_settings)]) -> dict:
    claims = read_session(settings, request.cookies.get(COOKIE_NAME))
    if claims is None:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="CDR session expired. Open CDR Analysis again.")
    return claims


Claims = Annotated[dict, Depends(cdr_claims)]


def _forbidden(detail: str = "This call is outside the case that is open") -> HTTPException:
    return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=detail)


def _clean_path(path: str) -> str:
    """The path after the route prefix. Refuses anything that could climb out of it or smuggle a second request."""
    segments = path.split("/")
    if any(s in ("..", ".") or "\\" in s or "\x00" in s or "%" in s for s in segments) or any(ord(c) < 32 for c in path):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid path")
    return path


def _query_case_guard(request: Request, claims: dict) -> None:
    """A case named in the query string must be the open case (any spelling of the parameter)."""
    for key, value in request.query_params.multi_items():
        if key.lower() in ("case_id", "caseid", "case") and value != claims["case_id"]:
            raise _forbidden()


async def _json_case_guard(request: Request, claims: dict) -> None:
    """A JSON body that names a case (case_id at any depth) must name the open case. The body is kept for the proxy."""
    if request.method not in _WRITE_METHODS or "json" not in request.headers.get("content-type", "").lower():
        return
    length = request.headers.get("content-length")
    if length is None or not length.isdigit() or int(length) > _MAX_JSON_CHECK:
        raise HTTPException(status_code=status.HTTP_413_REQUEST_ENTITY_TOO_LARGE, detail="JSON body too large or of unknown size")
    raw = await request.body()  # cached by Starlette: the proxy forwards the same bytes
    try:
        data = json.loads(raw or b"null")
    except ValueError:
        return  # not JSON after all: the service will refuse it

    def walk(node: object) -> None:
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and key.lower() in ("case_id", "caseid") and isinstance(value, str) and value != claims["case_id"]:
                    raise _forbidden()
                walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(data)


def _read_only_guard(request: Request, claims: dict, path: str = "") -> None:
    # "verify-integrity" re-hashes a stored file and records the check: it changes no case data, so a viewer may run it.
    if request.method in _WRITE_METHODS and claims.get("role", "viewer") == "viewer" and not path.endswith("/verify-integrity"):
        raise _forbidden("Your role is read-only in CDR Analysis")


# --- the forwarding itself --------------------------------------------------------------------------------------------------
def _client(app) -> httpx.AsyncClient:
    client = getattr(app.state, "cdr_http", None)
    if client is None:
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(connect=5.0, read=300.0, write=300.0, pool=30.0),
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16),
            follow_redirects=False,
            trust_env=False,  # never through a proxy configured for the outside world
        )
        app.state.cdr_http = client
    return client


async def _proxy(request: Request, target_url: str, extra_headers=None):
    """Send the request to a service and stream its answer back. `extra_headers`: a dict, or an async callable returning one."""
    if callable(extra_headers):
        extra_headers = await extra_headers()
    headers = {k: v for k, v in request.headers.items() if k.lower() not in _DROP_REQUEST}
    headers.update(extra_headers or {})
    has_body = request.method in _WRITE_METHODS
    client = _client(request.app)
    try:
        upstream = await client.send(
            client.build_request(request.method, target_url, headers=headers, content=request.stream() if has_body else None),
            stream=True,
        )
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return JSONResponse(status_code=503, content={"detail": "The CDR service is not running yet. Try again in a minute."})
    except httpx.TimeoutException:
        return JSONResponse(status_code=504, content={"detail": "The CDR service did not answer in time."})
    except httpx.HTTPError:
        log.exception("CDR proxy error for %s", request.url.path)
        return JSONResponse(status_code=502, content={"detail": "The CDR service could not be reached."})
    out = {k: v for k, v in upstream.headers.items() if k.lower() not in _DROP_RESPONSE}
    return StreamingResponse(upstream.aiter_raw(), status_code=upstream.status_code, headers=out,
                             background=BackgroundTask(upstream.aclose))


def _url(port: int, path: str, request: Request) -> str:
    query = request.url.query
    return f"http://127.0.0.1:{port}{path}" + (f"?{query}" if query else "")


# --- credentials ------------------------------------------------------------------------------------------------------------
def _d1_headers(settings: Settings, claims: dict) -> dict[str, str]:
    now = int(time.time())
    token = jwt.encode(
        {"sub": claims["sub"], "iss": D1_JWT_ISSUER, "aud": D1_JWT_AUDIENCE, "iat": now, "exp": now + 900,
         "case_ids": [claims["case_id"]], "roles": []},
        derive(settings, LABEL_D1_JWT), algorithm="HS256",
    )
    return {"authorization": f"Bearer {token}"}


_d3_cache: dict[tuple[str, str, str], tuple[float, str]] = {}
_d3_lock = asyncio.Lock()


def _d3_headers(request: Request, settings: Settings, claims: dict):
    async def build() -> dict[str, str]:
        tag = d3_tag(str(claims.get("role", "viewer")))
        key = (claims["sub"], claims["case_id"], tag)
        hit = _d3_cache.get(key)
        if hit and hit[0] > time.monotonic():
            return {"authorization": f"Bearer {hit[1]}"}
        async with _d3_lock:  # a page makes several calls at once: one token request for all of them
            hit = _d3_cache.get(key)
            if hit and hit[0] > time.monotonic():
                return {"authorization": f"Bearer {hit[1]}"}
            try:
                r = await _client(request.app).post(
                    f"http://127.0.0.1:{settings.cdr_d3_token_port}/__it/token",
                    headers={"x-it-internal": derive(settings, LABEL_INTERNAL)},
                    json={"user": claims["sub"], "case": claims["case_id"], "role": tag},
                )
            except httpx.HTTPError as error:
                raise HTTPException(status_code=503, detail="The CDR location service is not running yet.") from error
            if r.status_code != 200:
                raise HTTPException(status_code=502, detail="The CDR location service refused to open a session.")
            token = r.json()["token"]
            _d3_cache[key] = (time.monotonic() + 300, token)
            if len(_d3_cache) > 512:
                for stale in [k for k, v in _d3_cache.items() if v[0] <= time.monotonic()]:
                    _d3_cache.pop(stale, None)
            return {"authorization": f"Bearer {token}"}

    return build


# --- routes -------------------------------------------------------------------------------------------------------------------
@router.api_route("/proxy/d1/{path:path}", methods=_ALL_METHODS)
async def proxy_d1(path: str, request: Request, claims: Claims, settings: Annotated[Settings, Depends(get_settings)]):
    path = _clean_path(path)
    _read_only_guard(request, claims, path)
    _query_case_guard(request, claims)
    await _json_case_guard(request, claims)
    return await _proxy(request, _url(settings.cdr_d1_port, "/" + quote(path), request), _d1_headers(settings, claims))


@router.api_route("/proxy/d2/{path:path}", methods=_ALL_METHODS)
async def proxy_d2(path: str, request: Request, claims: Claims, settings: Annotated[Settings, Depends(get_settings)]):
    path = _clean_path(path)
    if path.split("/")[0].lower() == "import":
        # D2's own CSV import names its cases inside the file; imports go through the import screens (D1) instead.
        raise _forbidden("Import files with the Import & Evidence screens")
    _read_only_guard(request, claims)
    _query_case_guard(request, claims)
    await _json_case_guard(request, claims)
    if path.strip("/").lower() == "cases" and request.method == "GET":
        return await _d2_own_case_list(request, settings, claims)
    # D2 has no case access of its own behind this proxy: its identity is the analyst name in the session, and the open case is the
    # only one it may be asked about (it answers 422 itself when a case is required and missing).
    return await _proxy(request, _url(settings.cdr_d2_port, "/api/cdr/" + quote(path), request),
                        {"x-analyst-id": str(claims.get("analyst_id") or claims["sub"])})


async def _d2_own_case_list(request: Request, settings: Settings, claims: dict):
    """D2's own list names every case that has call records (its access rule allows everyone everywhere). This person's list is the
    open case only, like the case list of IPDR Analysis: a case that has no records yet is still listed (with none) so the screens open
    on it instead of on somebody else's case."""
    case_id = claims["case_id"]
    headers = {"x-analyst-id": str(claims.get("analyst_id") or claims["sub"]), "accept": "application/json"}
    try:
        upstream = await _client(request.app).get(_url(settings.cdr_d2_port, "/api/cdr/cases", request), headers=headers)
    except (httpx.ConnectError, httpx.ConnectTimeout):
        return JSONResponse(status_code=503, content={"detail": "The CDR service is not running yet. Try again in a minute."})
    except httpx.HTTPError:
        return JSONResponse(status_code=502, content={"detail": "The CDR service could not be reached."})
    if upstream.status_code != 200:
        return JSONResponse(status_code=upstream.status_code, content={"detail": "The CDR service refused the request."})
    try:
        items = [c for c in upstream.json().get("items", []) if isinstance(c, dict) and c.get("case_id") == case_id]
    except ValueError:
        return JSONResponse(status_code=502, content={"detail": "The CDR service sent an unreadable answer."})
    if not items:
        items = [{"case_id": case_id, "created_at": None, "record_count": 0, "first_record_at": None, "last_record_at": None}]
    return JSONResponse(content={"items": items})


@router.api_route("/proxy/d2-root/{path:path}", methods=["GET", "HEAD"])
async def proxy_d2_root(path: str, request: Request, claims: Claims, settings: Annotated[Settings, Depends(get_settings)]):
    path = _clean_path(path)
    if path not in _D2_ROOT_ALLOWED:
        raise _forbidden("Not available")
    return await _proxy(request, _url(settings.cdr_d2_port, "/" + path, request),
                        {"x-analyst-id": str(claims.get("analyst_id") or claims["sub"])})


@router.api_route("/cases/{case_id}/{path:path}", methods=_ALL_METHODS)
async def proxy_d3_case(case_id: str, path: str, request: Request, claims: Claims, settings: Annotated[Settings, Depends(get_settings)]):
    if case_id != claims["case_id"]:
        raise _forbidden()
    path = _clean_path(path)
    # No read-only guard here: D3 has read-only POSTs (searches, previews); its token for a viewer carries read rights only.
    _query_case_guard(request, claims)
    await _json_case_guard(request, claims)
    target = f"/api/cdr/cases/{quote(case_id, safe='')}/{quote(path)}"
    return await _proxy(request, _url(settings.cdr_d3_port, target, request), _d3_headers(request, settings, claims))


@router.api_route("/{root}", methods=_ALL_METHODS)
@router.api_route("/{root}/{path:path}", methods=_ALL_METHODS)
async def proxy_d3_global(root: str, request: Request, claims: Claims, settings: Annotated[Settings, Depends(get_settings)], path: str = ""):
    """Tower master data, evidence verification and D3 health: not named by case in the URL; D3's token for this session is limited to
    the open case, and D3 checks the case of every resource it returns."""
    if root not in _D3_ROOTS:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not found")
    path = _clean_path(path)
    _query_case_guard(request, claims)
    await _json_case_guard(request, claims)
    target = f"/api/cdr/{root}" + (f"/{quote(path)}" if path else "")
    return await _proxy(request, _url(settings.cdr_d3_port, target, request), _d3_headers(request, settings, claims))
