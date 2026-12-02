"""Headers on every API response (Step 14.2). The web server adds the page-level ones (deploy/Caddyfile).

Added here as well, so they hold even if the API is ever reached without that web server.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send


class ApiResponseHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        # Content-hashed build files of the CDR screens hold no case data; the route (api/cdr_ui.py) lets browsers keep them.
        cacheable_asset = scope.get("path", "").startswith(("/cdr-ui/assets/", "/assets/"))

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                # Case data must not stay in the browser's cache (shared office computers).
                if not cacheable_asset:
                    headers["Cache-Control"] = "no-store"
                # The browser must not guess a different content type (e.g. treat JSON as a page).
                headers["X-Content-Type-Options"] = "nosniff"
                # Browsers keep using HTTPS once they have seen it (only when the request really came in over TLS).
                if scope.get("scheme") == "https":
                    headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RequestSizeLimit:
    """Refuses a request whose declared body is larger than the address allows (what deploy/Caddyfile's request_body limits do).

    Only needed when this application runs without that web server in front (one service). The upload and evidence routes check the
    real size again themselves; this stops an oversized body before it is read.
    """

    # (path prefix, megabytes), first match wins: the same four limits as the Caddyfile.
    LIMITS = (("/api/cdr/", 110), ("/api/uploads", 25), ("/api/v1/repositories/", 110), ("/ipdr-ui/", 110), ("/api/", 1))

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and scope.get("method") in ("POST", "PUT", "PATCH"):
            path = scope.get("path", "")
            limit = next((mb for prefix, mb in self.LIMITS if path.startswith(prefix)), None)
            if limit is not None:
                declared = dict(scope.get("headers", [])).get(b"content-length")
                if declared is not None and declared.isdigit() and int(declared) > limit * 1024 * 1024:
                    body = b'{"detail":"The request is too large."}'
                    await send({"type": "http.response.start", "status": 413,
                                "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
                    await send({"type": "http.response.body", "body": body})
                    return
        await self.app(scope, receive, send)
