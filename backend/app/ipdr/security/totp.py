"""Time-based one-time passwords (RFC 6238 over RFC 4226 HOTP), standard library only (SEC-19, X-02).

Defaults match common authenticator apps: HMAC-SHA1, 6 digits, 30-second steps, unpadded base32 secrets.
Verification accepts the current step ±``window`` and returns the matched step, so the caller can refuse a
step that was already used (replay protection).
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from urllib.parse import quote, urlencode

STEP_S = 30
DIGITS = 6
_ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


def new_secret(nbytes: int = 20) -> str:
    """A random base32 secret (160 bits by default), without padding."""
    return base64.b32encode(secrets.token_bytes(nbytes)).decode().rstrip("=")


def _key(secret_b32: str) -> bytes:
    s = secret_b32.strip().replace(" ", "").upper()
    return base64.b32decode(s + "=" * (-len(s) % 8))


def hotp(key: bytes, counter: int, digits: int = DIGITS, algorithm: str = "SHA1") -> str:
    mac = hmac.new(key, struct.pack(">Q", counter), _ALGORITHMS[algorithm]).digest()
    offset = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[offset:offset + 4])[0] & 0x7FFFFFFF) % (10 ** digits)
    return str(code).zfill(digits)


def step_at(unix_time: float, step_s: int = STEP_S) -> int:
    return int(unix_time // step_s)


def code_at(secret_b32: str, unix_time: float, digits: int = DIGITS, algorithm: str = "SHA1") -> str:
    return hotp(_key(secret_b32), step_at(unix_time), digits, algorithm)


def verify(secret_b32: str, code: str, *, now: float | None = None, window: int = 1) -> int | None:
    """The step that ``code`` matches within ±``window`` steps of now, or None. Constant-time comparison."""
    code = (code or "").strip().replace(" ", "")
    if len(code) != DIGITS or not code.isdigit():
        return None
    key = _key(secret_b32)
    current = step_at(time.time() if now is None else now)
    matched = None
    for step in range(current - window, current + window + 1):
        if hmac.compare_digest(hotp(key, step), code):
            matched = step
    return matched


def otpauth_uri(secret_b32: str, account: str, issuer: str) -> str:
    """Key URI for authenticator apps (manual entry or a QR code made elsewhere)."""
    label = quote(f"{issuer}:{account}", safe="")
    return f"otpauth://totp/{label}?" + urlencode({"secret": secret_b32, "issuer": issuer, "algorithm": "SHA1",
                                                   "digits": DIGITS, "period": STEP_S})
