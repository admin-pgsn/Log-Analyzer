"""DEV-ONLY identity provider (adapter key ``dev_stub`` for port ``identity_provider``).

Stand-in for the PROPOSED shared identity service (contract C-10). It accepts only signed
SAMPLE development tokens; it is NOT a login system and stores no users or passwords.

Token format (DEV-ONLY, Step 7 plan Stage 7.2):

    Authorization: Bearer SAMPLE-D3-v1-DEV.<base64url(JSON claims)>.<base64url(HMAC-SHA-256)>

Claims: ``dataset`` (must be SAMPLE-D3-v1), ``iss`` (DEV issuer), ``aud`` (CDR module
audience), ``sub`` (must start with ``SAMPLE-D3-v1-``), ``kind`` (human/service), ``iat``,
``exp`` (max lifetime 8 h), ``mfa`` (bool), optional ``methods`` and ``obo``, ``kid`` (key
version). The signature is an HMAC computed by the KeyProvider with the derivation context
``dev-identity-v1`` (key separation from pseudonyms), so no new secret is introduced.
"""

from __future__ import annotations

import base64
import binascii
import hmac
import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from app.cdr.core.location_config import Settings
from app.cdr.integrations.ports import (
    InvalidCredentials,
    KeyProvider,
    KeyProviderError,
    KeyPurpose,
    SecurityUnavailable,
)
from app.cdr.security.context import (
    SUBJECT_ID_PATTERN,
    AuthenticationContext,
    Principal,
    PrincipalKind,
    RequestCredentials,
    SecurityTypeError,
)
from app.cdr.integrations.sample_adapters import SAMPLE_DATASET

TOKEN_PREFIX = f"{SAMPLE_DATASET}-DEV"
DEV_ISSUER = "d3-dev-identity"
SIGNING_CONTEXT = b"dev-identity-v1"
SIGNING_PURPOSE = KeyPurpose.REPORT_PSEUDONYM  # MAC purpose; separated by SIGNING_CONTEXT
MAX_LIFETIME = timedelta(hours=8)
CLOCK_SKEW = timedelta(seconds=60)
MAX_TOKEN_CHARS = 4096
SUBJECT_PREFIX = f"{SAMPLE_DATASET}-"
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")
_KNOWN_CLAIMS = {
    "dataset",
    "iss",
    "aud",
    "sub",
    "kind",
    "iat",
    "exp",
    "mfa",
    "methods",
    "obo",
    "kid",
}

Clock = Callable[[], datetime]


def _b64encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


def _b64decode(text: str) -> bytes:
    if not text or not _B64URL.fullmatch(text):
        raise InvalidCredentials("malformed token")
    try:
        return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))
    except (binascii.Error, ValueError):
        raise InvalidCredentials("malformed token") from None


def _utc_now() -> datetime:
    return datetime.now(UTC)


class SampleTokenIdentityProvider:
    """DEV-ONLY implementation of the IdentityProvider port (SAMPLE tokens only)."""

    def __init__(self, key_provider: KeyProvider, *, audience: str, clock: Clock = _utc_now):
        self._keys = key_provider
        self._audience = audience
        self._clock = clock

    def __repr__(self) -> str:
        return f"SampleTokenIdentityProvider(DEV-ONLY, audience={self._audience!r})"

    __str__ = __repr__

    # ------------------------------------------------------------------ signing
    def _signature(self, signing_input: bytes, key_version: str | None) -> tuple[bytes, str]:
        try:
            mac = self._keys.hmac_sha256(
                SIGNING_PURPOSE, signing_input, context=SIGNING_CONTEXT, key_version=key_version
            )
        except KeyProviderError:
            raise InvalidCredentials("token signed with an unknown key") from None
        return mac.digest, mac.key_version

    def issue(
        self,
        subject_id: str,
        *,
        kind: PrincipalKind = PrincipalKind.HUMAN,
        lifetime: timedelta = timedelta(minutes=30),
        mfa: bool = True,
        methods: tuple[str, ...] = ("pwd", "otp"),
        on_behalf_of: str | None = None,
    ) -> str:
        """Issue a SAMPLE development token (tests and the DEV-ONLY token CLI only)."""
        if not subject_id.startswith(SUBJECT_PREFIX) or not SUBJECT_ID_PATTERN.fullmatch(
            subject_id
        ):
            raise ValueError(f"DEV tokens are issued only for {SUBJECT_PREFIX}* subjects")
        if not timedelta(0) < lifetime <= MAX_LIFETIME:
            raise ValueError("token lifetime must be between 0 and 8 hours")
        now = self._clock()
        claims = {
            "dataset": SAMPLE_DATASET,
            "iss": DEV_ISSUER,
            "aud": self._audience,
            "sub": subject_id,
            "kind": PrincipalKind(kind).value,
            "iat": int(now.timestamp()),
            "exp": int((now + lifetime).timestamp()),
            "mfa": bool(mfa),
            "methods": list(methods),
            "kid": self._keys.active_version(SIGNING_PURPOSE),
        }
        if on_behalf_of is not None:
            claims["obo"] = on_behalf_of
        body = _b64encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode())
        signing_input = f"{TOKEN_PREFIX}.{body}".encode()
        digest, _ = self._signature(signing_input, claims["kid"])
        return f"{TOKEN_PREFIX}.{body}.{_b64encode(digest)}"

    # ------------------------------------------------------------------ port method
    def authenticate(self, credentials: RequestCredentials, *, timeout_seconds: float) -> Principal:
        if not isinstance(credentials, RequestCredentials) or credentials.authorization is None:
            raise InvalidCredentials("no credential")
        scheme, _, token = credentials.authorization.partition(" ")
        if scheme.lower() != "bearer" or not token or " " in token:
            raise InvalidCredentials("unsupported credential")
        if len(token) > MAX_TOKEN_CHARS:
            raise InvalidCredentials("credential too long")
        parts = token.split(".")
        if len(parts) != 3 or parts[0] != TOKEN_PREFIX:
            raise InvalidCredentials("malformed token")
        claims_raw = _b64decode(parts[1])
        given_signature = _b64decode(parts[2])
        try:
            claims = json.loads(claims_raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise InvalidCredentials("malformed token") from None
        if not isinstance(claims, dict) or not set(claims) <= _KNOWN_CLAIMS:
            raise InvalidCredentials("malformed token")
        kid = claims.get("kid")
        if not isinstance(kid, str):
            raise InvalidCredentials("malformed token")
        expected, _ = self._signature(f"{parts[0]}.{parts[1]}".encode(), kid)
        if not hmac.compare_digest(expected, given_signature):
            raise InvalidCredentials("bad signature")
        return self._principal(claims)

    def _principal(self, claims: dict) -> Principal:
        now = self._clock()
        if claims.get("dataset") != SAMPLE_DATASET or claims.get("iss") != DEV_ISSUER:
            raise InvalidCredentials("not a SAMPLE development token")
        if claims.get("aud") != self._audience:
            raise InvalidCredentials("wrong audience")
        subject = claims.get("sub")
        if not isinstance(subject, str) or not subject.startswith(SUBJECT_PREFIX):
            raise InvalidCredentials("not a SAMPLE subject")
        iat, exp = claims.get("iat"), claims.get("exp")
        if type(iat) is not int or type(exp) is not int:
            raise InvalidCredentials("malformed token")
        issued = datetime.fromtimestamp(iat, UTC)
        expires = datetime.fromtimestamp(exp, UTC)
        if expires - issued > MAX_LIFETIME or expires <= issued:
            raise InvalidCredentials("token lifetime not allowed")
        if issued > now + CLOCK_SKEW:
            raise InvalidCredentials("token not yet valid")
        if now >= expires:
            raise InvalidCredentials("token expired")
        obo = claims.get("obo")
        if obo is not None and (not isinstance(obo, str) or not obo.startswith(SUBJECT_PREFIX)):
            raise InvalidCredentials("not a SAMPLE subject")
        try:
            return Principal(
                subject_id=subject,
                kind=claims.get("kind"),
                issuer=DEV_ISSUER,
                audience=(self._audience,),
                authenticated_at=issued,
                auth_context=AuthenticationContext(
                    mfa=claims.get("mfa"), methods=tuple(claims.get("methods") or ())
                ),
                expires_at=expires,
                on_behalf_of=obo,
                sample=True,
            )
        except (SecurityTypeError, TypeError):
            raise InvalidCredentials("invalid token claims") from None


def build_sample_identity_provider(settings: Settings) -> SampleTokenIdentityProvider:
    """Factory used by app.cdr.integrations.loader (refuses production as a last line of defence)."""
    if settings.is_production:
        raise SecurityUnavailable("DEV-ONLY identity provider refused in production")
    from app.cdr.integrations.loader import load_adapter

    return SampleTokenIdentityProvider(
        load_adapter("key_provider", settings), audience=settings.security_audience
    )
