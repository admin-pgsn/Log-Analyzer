"""Keyed pseudonymisation of telecom identifiers (plan v2.1, section 3).

Why not plain SHA-256: phone numbers, IMEIs and IMSIs come from small, predictable ranges,
so an unkeyed hash can be reversed by trying every candidate. Tokens here are
HMAC-SHA-256 values computed by the KeyProvider with a secret key that never leaves it.

Token format (at least 128 bits of HMAC output; 160 bits used):

    PSN:<identifier_type>:<key_version>:<32 lowercase base32 characters>

Scopes:
* AUDIT  - deployment-wide key, so the same number gets the same token in every audit event
           (allows authorised correlation and search). Context = "audit".
* REPORT - separate key, derived per case (context = "case:<case_id>"), so pseudonymised
           reports from different cases cannot be linked to each other.

Canonicalisation here removes formatting only (spaces, dashes, dots, brackets, slashes, a
leading "+"). Full normalisation (for example country-code handling) belongs to the shared
normalisation rules agreed with Developer 1 (contract C-02, PROPOSED); callers must pass
values already normalised by those rules for tokens to match across modules.
"""

from __future__ import annotations

import base64
import hmac
import re
from dataclasses import dataclass
from enum import StrEnum

from app.cdr.integrations.ports import KEY_VERSION_PATTERN, KeyProvider, KeyPurpose

TOKEN_PREFIX = "PSN"  # noqa: S105 - token label, not a secret
TOKEN_DIGEST_BYTES = 20  # 160 bits
MESSAGE_DOMAIN = b"d3-psn-v1"
_SEPARATOR = b"\x1f"
_FORMATTING = re.compile(r"[\s\-.()/]")
_TOKEN_PATTERN = re.compile(
    rf"^{TOKEN_PREFIX}:(msisdn|imei|imsi):([A-Za-z0-9._-]{{1,64}}):([a-z2-7]{{32}})$"
)


class IdentifierType(StrEnum):
    MSISDN = "msisdn"
    IMEI = "imei"
    IMSI = "imsi"


# Digit-length bounds per identifier type (format check only; see module docstring).
IDENTIFIER_LENGTHS: dict[IdentifierType, tuple[int, int]] = {
    IdentifierType.MSISDN: (6, 15),
    IdentifierType.IMEI: (14, 16),
    IdentifierType.IMSI: (6, 15),
}


class PseudonymScope(StrEnum):
    AUDIT = "audit"
    REPORT = "report"


class InvalidIdentifier(ValueError):
    """Raised for malformed identifiers. The message never contains the submitted value."""


class InvalidToken(ValueError):
    pass


@dataclass(frozen=True)
class Pseudonym:
    token: str
    identifier_type: IdentifierType
    scope: PseudonymScope
    key_version: str


def canonicalize(identifier_type: IdentifierType, value: str) -> str:
    cleaned = _FORMATTING.sub("", value.strip())
    if cleaned.startswith("+"):
        cleaned = cleaned[1:]
    if not cleaned or not (cleaned.isascii() and cleaned.isdigit()):
        raise InvalidIdentifier(
            f"{identifier_type.value} must contain only digits after removing formatting"
        )
    low, high = IDENTIFIER_LENGTHS[identifier_type]
    if not low <= len(cleaned) <= high:
        raise InvalidIdentifier(f"{identifier_type.value} must have {low}-{high} digits")
    return cleaned


class Pseudonymiser:
    def __init__(self, key_provider: KeyProvider) -> None:
        self._keys = key_provider

    def pseudonymise(
        self,
        identifier_type: IdentifierType,
        value: str,
        scope: PseudonymScope = PseudonymScope.AUDIT,
        *,
        case_id: str | None = None,
        key_version: str | None = None,
    ) -> Pseudonym:
        purpose, context = self._purpose_and_context(scope, case_id)
        canonical = canonicalize(identifier_type, value)
        message = _SEPARATOR.join(
            [MESSAGE_DOMAIN, identifier_type.value.encode(), canonical.encode()]
        )
        mac = self._keys.hmac_sha256(purpose, message, context=context, key_version=key_version)
        if not KEY_VERSION_PATTERN.fullmatch(mac.key_version):
            raise InvalidToken("key provider returned an unsafe key version label")
        encoded = base64.b32encode(mac.digest[:TOKEN_DIGEST_BYTES]).decode().rstrip("=").lower()
        token = f"{TOKEN_PREFIX}:{identifier_type.value}:{mac.key_version}:{encoded}"
        return Pseudonym(token, identifier_type, scope, mac.key_version)

    def candidate_tokens(
        self,
        identifier_type: IdentifierType,
        value: str,
        scope: PseudonymScope = PseudonymScope.AUDIT,
        *,
        case_id: str | None = None,
    ) -> list[str]:
        """Tokens for every usable key version - used to search events made before rotation."""
        purpose, _ = self._purpose_and_context(scope, case_id)
        return [
            self.pseudonymise(identifier_type, value, scope, case_id=case_id, key_version=v).token
            for v in self._keys.versions(purpose)
        ]

    def matches(
        self,
        token: str,
        identifier_type: IdentifierType,
        value: str,
        scope: PseudonymScope = PseudonymScope.AUDIT,
        *,
        case_id: str | None = None,
    ) -> bool:
        parsed = _TOKEN_PATTERN.fullmatch(token)
        if not parsed or parsed.group(1) != identifier_type.value:
            raise InvalidToken("malformed pseudonym token or identifier type mismatch")
        expected = self.pseudonymise(
            identifier_type, value, scope, case_id=case_id, key_version=parsed.group(2)
        ).token
        return hmac.compare_digest(expected, token)

    @staticmethod
    def _purpose_and_context(
        scope: PseudonymScope, case_id: str | None
    ) -> tuple[KeyPurpose, bytes]:
        if scope is PseudonymScope.AUDIT:
            return KeyPurpose.AUDIT_PSEUDONYM, b"audit"
        if not case_id or not case_id.strip():
            raise ValueError("case_id is required for report-scope pseudonyms")
        return KeyPurpose.REPORT_PSEUDONYM, b"case:" + case_id.encode()
