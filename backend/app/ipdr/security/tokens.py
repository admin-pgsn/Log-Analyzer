"""AuthProvider swap point (ARCHITECTURE §14.4): Stage 1 issues and validates local HS256 JWTs.

The token only identifies the user (``sub``) and its validity window. Roles, the active flag and
the password-change time are re-read from the database on every request (``accounts.load_principal``),
so deactivation, role changes and password changes take effect immediately. Stage 4 replaces this
class with an OIDC resource-server implementation of the same ``AuthProvider`` protocol.

SEC-19: tokens carry ``amr`` (``["pwd"]`` or ``["pwd", "otp"]``, RFC 8176) and a purpose: ``access`` tokens for
the API, short-lived ``mfa`` tokens that only allow the second login step. A token is accepted only for its own
purpose.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import NamedTuple, Protocol

import jwt

ISSUER = "ipdr-local"
ALGORITHM = "HS256"
PURPOSES = ("access", "mfa")
MFA_STEP_TTL = timedelta(minutes=5)     # time allowed between the password and the code


class TokenError(ValueError):
    pass


class TokenInfo(NamedTuple):
    user_id: int
    issued_at: datetime
    mfa: bool                     # the second factor was verified for this token
    cases: tuple[str, ...] | None = None   # case refs this token is limited to (None = not limited)


class AuthProvider(Protocol):
    def issue(self, user_id: int, *, mfa: bool = False, purpose: str = "access",
              cases: list[str] | None = None) -> tuple[str, int]:
        ...

    def validate(self, token: str, *, purpose: str = "access") -> TokenInfo:
        """Return the token's user, issue time and MFA flag, or raise TokenError."""
        ...


class LocalJwtProvider:
    def __init__(self, secret: str, ttl_minutes: int):
        if len(secret) < 32:
            raise ValueError("JWT secret must be at least 32 characters")
        self._secret, self._ttl = secret, timedelta(minutes=ttl_minutes)

    def issue(self, user_id: int, *, mfa: bool = False, purpose: str = "access",
              cases: list[str] | None = None) -> tuple[str, int]:
        if purpose not in PURPOSES:
            raise ValueError(f"unknown token purpose {purpose!r}")
        now = datetime.now(timezone.utc)
        ttl = MFA_STEP_TTL if purpose == "mfa" else self._ttl
        claims = {"sub": str(user_id), "iss": ISSUER, "iat": now, "nbf": now, "exp": now + ttl,
                  "jti": uuid.uuid4().hex, "pur": purpose, "amr": ["pwd", "otp"] if mfa else ["pwd"]}
        if cases is not None:             # the embedding application limits this token to these cases (may be empty)
            claims["cs"] = sorted(set(cases))
        return jwt.encode(claims, self._secret, algorithm=ALGORITHM), int(ttl.total_seconds())

    def validate(self, token: str, *, purpose: str = "access") -> TokenInfo:
        try:
            claims = jwt.decode(token, self._secret, algorithms=[ALGORITHM], issuer=ISSUER,
                                options={"require": ["exp", "iat", "sub", "iss"]})
            if claims.get("pur", "access") != purpose:
                raise ValueError("wrong token purpose")
            cases = claims.get("cs")
            if cases is not None and (not isinstance(cases, list) or not all(isinstance(c, str) for c in cases)):
                raise ValueError("bad case list")
            return TokenInfo(int(claims["sub"]), datetime.fromtimestamp(claims["iat"], tz=timezone.utc),
                             "otp" in claims.get("amr", []), None if cases is None else tuple(cases))
        except (jwt.PyJWTError, ValueError, KeyError, TypeError) as exc:
            raise TokenError(type(exc).__name__) from None
