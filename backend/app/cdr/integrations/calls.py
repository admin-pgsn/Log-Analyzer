"""Call helper and paging cursors for the Step 8 data ports.

``call_source`` runs a port call with a time limit (D3 enforces it itself, decision O-7):

* no answer in time        -> ``SourceTimeout``      (HTTP 503)
* ``SourceError`` raised    -> passed through
* any other exception      -> ``SourceUnavailable``  (HTTP 503)

``CursorCodec`` wraps a provider's opaque cursor into a D3 cursor that is bound, with an
HMAC from the key provider, to the exact query and to the provider cursor itself. A cursor
reused with another query, or modified, is rejected (``InvalidCursor``). The cursor never
contains the query, identifiers or an unkeyed hash of them.
"""

from __future__ import annotations

import base64
import hmac
import json
import logging
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from app.cdr.integrations.ports import KeyProvider, KeyPurpose
from app.cdr.integrations.sources import (
    CURSOR_PATTERN,
    InvalidCursor,
    SourceError,
    SourceTimeout,
    SourceUnavailable,
)

logger = logging.getLogger("d3.integrations")

CURSOR_VERSION = 1
CURSOR_CONTEXT = b"d3-page-cursor-v1"
CURSOR_KEY_PURPOSE = KeyPurpose.AUDIT_PSEUDONYM  # derived key with its own context
MAX_PROVIDER_CURSOR = 1024


def call_source[T](fn: Callable[..., T], timeout: float, *args: Any, **kwargs: Any) -> T:
    """Run a data-port call with a time limit; errors fail closed (never partial data)."""
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="d3-source-call")
    try:
        future = executor.submit(fn, *args, **kwargs, timeout_seconds=timeout)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            raise SourceTimeout(f"no answer within {timeout:g} s") from None
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001 - any adapter fault means "unavailable"
            logger.warning("data port error (%s)", type(exc).__name__)
            raise SourceUnavailable(f"unexpected error ({type(exc).__name__})") from None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def call_with_limit[T](fn: Callable[[], T], timeout: float) -> T:
    """Like ``call_source`` for calls without a ``timeout_seconds`` argument (stream chunks)."""
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="d3-source-chunk")
    try:
        future = executor.submit(fn)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            raise SourceTimeout(f"no chunk within {timeout:g} s") from None
        except SourceError:
            raise
        except Exception as exc:  # noqa: BLE001
            logger.warning("data stream error (%s)", type(exc).__name__)
            raise SourceUnavailable(f"stream error ({type(exc).__name__})") from None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class CursorCodec:
    """D3 paging cursors bound to the query (HMAC via the key provider, contract C-11)."""

    def __init__(self, key_provider: KeyProvider) -> None:
        self._keys = key_provider

    def _mac(self, query_material: bytes, provider_cursor: str, key_version: str | None) -> Any:
        message = query_material + b"\x00" + provider_cursor.encode("utf-8")
        return self._keys.hmac_sha256(
            CURSOR_KEY_PURPOSE, message, context=CURSOR_CONTEXT, key_version=key_version
        )

    def encode(self, query_material: bytes, provider_cursor: str) -> str:
        if (
            not isinstance(provider_cursor, str)
            or not 0 < len(provider_cursor) <= MAX_PROVIDER_CURSOR
        ):
            raise InvalidCursor("provider cursor is not usable")
        mac = self._mac(query_material, provider_cursor, None)
        body = {
            "v": CURSOR_VERSION,
            "k": mac.key_version,
            "m": mac.digest.hex()[:32],
            "p": provider_cursor,
        }
        token = _b64(json.dumps(body, separators=(",", ":"), sort_keys=True).encode("utf-8"))
        if not CURSOR_PATTERN.fullmatch(token):
            raise InvalidCursor("cursor too long")
        return token

    def decode(self, token: str, query_material: bytes) -> str:
        try:
            body = json.loads(_unb64(token))
            version, key_version, mac_hex, provider_cursor = (
                body["v"],
                body["k"],
                body["m"],
                body["p"],
            )
        except Exception:  # noqa: BLE001 - any malformed cursor is simply invalid
            raise InvalidCursor("cursor is malformed") from None
        if version != CURSOR_VERSION or not isinstance(provider_cursor, str):
            raise InvalidCursor("cursor is malformed")
        if not isinstance(key_version, str) or not isinstance(mac_hex, str):
            raise InvalidCursor("cursor is malformed")
        try:
            expected = self._mac(query_material, provider_cursor, key_version).digest.hex()[:32]
        except Exception:  # noqa: BLE001 - unknown key version etc.
            raise InvalidCursor("cursor is not valid") from None
        if not hmac.compare_digest(expected, mac_hex):
            raise InvalidCursor("cursor does not belong to this query")
        return provider_cursor
