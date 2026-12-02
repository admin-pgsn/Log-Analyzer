"""Request limits middleware (Step 7, plan Stage 7.7).

* JSON bodies (``application/json`` / ``+json``) larger than ``D3_MAX_JSON_BODY_BYTES``
  -> 413 ``PAYLOAD_TOO_LARGE`` (checked against Content-Length and while reading);
* JSON nested deeper than ``D3_MAX_JSON_DEPTH`` -> 400 ``VALIDATION_ERROR``;
* the same query parameter given twice -> 400 ``VALIDATION_ERROR`` (except names declared
  repeatable, e.g. ``entity`` from the v2 API design).

Uploads (multipart) are not affected; they have their own limits (Step 5). Error bodies never
echo submitted values or parameter names.
"""

from __future__ import annotations

from urllib.parse import parse_qsl

from starlette.datastructures import Headers
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.cdr.api.errors import ErrorCode, error_payload
from app.cdr.schemas.common import ErrorDetail

REPEATABLE_QUERY_PARAMS = frozenset({"entity"})


def json_depth_exceeds(body: bytes, max_depth: int) -> bool:
    depth = 0
    in_string = escaped = False
    for byte in body:
        if in_string:
            if escaped:
                escaped = False
            elif byte == 0x5C:  # backslash
                escaped = True
            elif byte == 0x22:  # quote
                in_string = False
        elif byte == 0x22:
            in_string = True
        elif byte in (0x5B, 0x7B):  # [ {
            depth += 1
            if depth > max_depth:
                return True
        elif byte in (0x5D, 0x7D):
            depth -= 1
    return False


def _is_json(content_type: str | None) -> bool:
    media = (content_type or "").split(";")[0].strip().lower()
    return media == "application/json" or media.endswith("+json")


class RequestLimitsMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_json_body_bytes: int,
        max_json_depth: int,
        repeatable_query_params: frozenset[str] = REPEATABLE_QUERY_PARAMS,
    ) -> None:
        self.app = app
        self.max_bytes = max_json_body_bytes
        self.max_depth = max_json_depth
        self.repeatable = repeatable_query_params

    async def _reject(
        self, scope: Scope, receive: Receive, send: Send, status: int, code: ErrorCode, issue: str
    ) -> None:
        message = "The request is too large." if status == 413 else "The request is invalid."
        response = JSONResponse(
            status_code=status,
            content=error_payload(code, message, [ErrorDetail(field=None, issue=issue)]),
        )
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        names = [
            k
            for k, _ in parse_qsl(
                scope.get("query_string", b"").decode("latin-1"), keep_blank_values=True
            )
        ]
        if any(names.count(n) > 1 for n in set(names) if n not in self.repeatable):
            await self._reject(
                scope, receive, send, 400, ErrorCode.VALIDATION_ERROR, "duplicate query parameter"
            )
            return
        headers = Headers(scope=scope)
        if not _is_json(headers.get("content-type")):
            await self.app(scope, receive, send)
            return
        declared = headers.get("content-length")
        if declared and declared.isdigit() and int(declared) > self.max_bytes:
            await self._reject(
                scope, receive, send, 413, ErrorCode.PAYLOAD_TOO_LARGE, "JSON body too large"
            )
            return
        body = bytearray()
        more = True
        while more:
            message = await receive()
            if message["type"] != "http.request":
                break
            body.extend(message.get("body", b""))
            if len(body) > self.max_bytes:
                await self._reject(
                    scope, receive, send, 413, ErrorCode.PAYLOAD_TOO_LARGE, "JSON body too large"
                )
                return
            more = message.get("more_body", False)
        if json_depth_exceeds(bytes(body), self.max_depth):
            await self._reject(
                scope, receive, send, 400, ErrorCode.VALIDATION_ERROR, "JSON nested too deeply"
            )
            return
        replayed = False

        async def replay() -> Message:
            nonlocal replayed
            if not replayed:
                replayed = True
                return {"type": "http.request", "body": bytes(body), "more_body": False}
            return await receive()

        await self.app(scope, replay, send)
