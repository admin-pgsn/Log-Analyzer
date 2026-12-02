"""Request context middleware (pure ASGI).

* Assigns a request ID (accepts a safe caller-supplied one, otherwise generates a UUID).
* Adds the request ID header to every response, including unexpected 500 errors.
* Converts any unhandled exception into the standard INTERNAL_ERROR envelope without
  exposing internal details. Request bodies are never logged.
* In non-production environments, marks every response with the SAMPLE dataset label so
  clients can display the "DEVELOPMENT - SAMPLE DATA" banner.
"""

from __future__ import annotations

import logging

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.cdr.api.errors import internal_error_payload
from app.cdr.api.request_context import accept_or_generate, request_id_var

logger = logging.getLogger("d3.api")

DATA_MODE_HEADER = "X-D3-Data-Mode"


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp, header_name: str, data_mode: str | None) -> None:
        self.app = app
        self.header_name = header_name
        self.data_mode = data_mode

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = accept_or_generate(Headers(scope=scope).get(self.header_name))
        token = request_id_var.set(request_id)
        scope.setdefault("state", {})["request_id"] = request_id
        response_started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
                headers = MutableHeaders(scope=message)
                headers[self.header_name] = request_id
                if self.data_mode:
                    headers[DATA_MODE_HEADER] = self.data_mode
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception:
            logger.exception("Unhandled error (request_id=%s)", request_id)
            if response_started:
                raise
            response = JSONResponse(status_code=500, content=internal_error_payload())
            await response(scope, receive, send_with_headers)
        finally:
            request_id_var.reset(token)
