"""Credential extraction from an HTTP request (Step 7, Stage 7.3).

Only the ``Authorization`` header is read. Identity-like headers (``X-User``,
``X-Forwarded-User``, ``X-Remote-User``, ``X-Auth-*``, ...) and body fields such as
``user_id`` are never read: the identity comes only from the IdentityProvider port.
"""

from __future__ import annotations

from starlette.requests import HTTPConnection

from app.cdr.api.request_context import current_request_id
from app.cdr.integrations.ports import InvalidCredentials
from app.cdr.security.context import MAX_CREDENTIAL_CHARS, RequestCredentials, SecurityTypeError

# Credential schemes D3 accepts at the HTTP layer. Bearer is PROPOSED (decision D-01).
ALLOWED_SCHEMES = frozenset({"bearer"})


def credentials_from_request(connection: HTTPConnection) -> RequestCredentials:
    """Exactly one Authorization header with an allowed scheme, else InvalidCredentials."""
    values = connection.headers.getlist("authorization")
    if not values:
        raise InvalidCredentials("no credential")
    if len(values) != 1:
        raise InvalidCredentials("duplicate credential headers")
    value = values[0]
    if len(value) > MAX_CREDENTIAL_CHARS:
        raise InvalidCredentials("credential too long")
    scheme, _, rest = value.partition(" ")
    if scheme.lower() not in ALLOWED_SCHEMES or not rest.strip():
        raise InvalidCredentials("unsupported credential scheme")
    try:
        return RequestCredentials(authorization=value, request_id=current_request_id())
    except SecurityTypeError:
        raise InvalidCredentials("malformed credential") from None
