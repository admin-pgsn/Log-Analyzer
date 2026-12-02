"""Ports (interfaces) used by Developer 3.

Step 3 defines the ``KeyProvider`` port (integration contract C-11, PROPOSED).
Step 5 defines the ``MalwareScanner`` port (contract C-14, PROPOSED).
Step 6 defines the ``EventDestination`` port used by the shared audit store (C-05) and the
shared chain-of-custody store (C-06), both PROPOSED.
Step 7 (Stage 7.1) defines the security ports ``IdentityProvider`` (C-10),
``AuthorizationService`` (C-15) and ``CaseAccessService`` (C-09), all PROPOSED; their types
live in ``app.cdr.security.context``.
The remaining ports are added in Phase 0 Step 8.

Design rule (plan v2.1, sections 3 and 12): key material stays inside the key provider.
Callers ask the provider to *wrap/unwrap* data keys and to *compute HMACs*; they never
receive the key-encryption keys (KEKs) or HMAC master keys themselves. This lets the
production adapter delegate to the Purchaser's key management system (KMS/HSM).
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol, runtime_checkable

from app.cdr.security.context import (
    AuthorizationDecision,
    AuthorizationRequest,
    CaseAccessDecision,
    CaseAccessRequest,
    Principal,
    RequestCredentials,
)


class KeyPurpose(StrEnum):
    """Each purpose has its own independent keys (key separation)."""

    FILE_ENCRYPTION = "file_encryption"  # KEK that wraps per-file data keys (Step 4)
    AUDIT_PSEUDONYM = "audit_pseudonym"  # deployment-wide HMAC key for audit pseudonyms
    REPORT_PSEUDONYM = "report_pseudonym"  # HMAC key, derived per case for reports


WRAP_PURPOSES = frozenset({KeyPurpose.FILE_ENCRYPTION})
MAC_PURPOSES = frozenset({KeyPurpose.AUDIT_PSEUDONYM, KeyPurpose.REPORT_PSEUDONYM})

# Key version labels appear inside pseudonym tokens and file headers, so they must be safe.
KEY_VERSION_PATTERN = re.compile(r"^[A-Za-z0-9._-]{1,64}$")


class KeyProviderError(Exception):
    """Base class for key provider failures. Messages never contain key material."""


class KeyVersionNotFound(KeyProviderError):
    pass


class KeyPurposeMismatch(KeyProviderError):
    pass


class KeyUnwrapError(KeyProviderError):
    """The wrapped key failed its integrity check (wrong KEK or tampered ciphertext)."""


@dataclass(frozen=True)
class WrappedKey:
    """A data key encrypted under a KEK. Safe to store next to the encrypted data."""

    purpose: KeyPurpose
    key_version: str
    ciphertext: bytes = field(repr=False)


@dataclass(frozen=True)
class MacResult:
    key_version: str
    digest: bytes = field(repr=False)


class ScanVerdict(StrEnum):
    """Malware scan outcome. ONLY ``CLEAN`` permits a file to be released."""

    CLEAN = "clean"
    DETECTED = "detected"
    INCONCLUSIVE = "inconclusive"  # e.g. size/recursion/archive limits reached, encrypted content
    ERROR = "error"  # scanner reported an error
    UNAVAILABLE = "unavailable"  # scanner could not be reached
    TIMEOUT = "timeout"  # no answer within the time limit


@dataclass(frozen=True)
class ScanResult:
    verdict: ScanVerdict
    engine: str
    engine_version: str | None = None
    signature_version: str | None = None
    threat_names: tuple[str, ...] = ()
    detail: str | None = None
    scanned_bytes: int = 0


@runtime_checkable
class MalwareScanner(Protocol):
    """Malware scanner port (production adapter contract PROPOSED, see INTEGRATION_CONTRACTS).

    Contract for every adapter:
    * read the plaintext ONLY from ``chunks`` (never from disk, never execute anything);
    * return a ``ScanResult``; map engine-specific outcomes to ``ScanVerdict``;
    * report inability to decide as INCONCLUSIVE/ERROR/UNAVAILABLE - never as CLEAN;
    * do NOT swallow exceptions raised by ``chunks`` (they signal integrity failures);
    * respect ``timeout_seconds`` (the caller also enforces it independently).
    """

    def scan(
        self,
        chunks: Iterable[bytes],
        *,
        size_bytes: int,
        scan_reference: str,
        timeout_seconds: float,
    ) -> ScanResult: ...


@runtime_checkable
class KeyProvider(Protocol):
    """PROPOSED contract C-11 (platform key management, keys owned by the Purchaser)."""

    def active_version(self, purpose: KeyPurpose) -> str:
        """Version used for new wrap/HMAC operations."""
        ...

    def versions(self, purpose: KeyPurpose) -> tuple[str, ...]:
        """All usable versions, active first, then retired (still valid for unwrap/verify)."""
        ...

    def wrap_key(self, purpose: KeyPurpose, key_material: bytes) -> WrappedKey:
        """Encrypt a data key with the active KEK of ``purpose``."""
        ...

    def unwrap_key(self, wrapped: WrappedKey) -> bytes:
        """Decrypt a data key. Raises KeyVersionNotFound or KeyUnwrapError."""
        ...

    def hmac_sha256(
        self,
        purpose: KeyPurpose,
        message: bytes,
        *,
        context: bytes,
        key_version: str | None = None,
    ) -> MacResult:
        """HMAC-SHA-256 with a key derived from the purpose key and ``context``.

        ``context`` gives key separation inside a purpose (for example one derived key per
        case). Equivalent to "derived keys with context" in common KMS products.
        """
        ...


# --------------------------------------------------------------------------------------
# Event destinations (Step 6): shared audit store (C-05) and custody store (C-06)
# --------------------------------------------------------------------------------------

DELIVERY_SCHEMA = "d3.delivery.v0"  # PROPOSED envelope schema


@dataclass(frozen=True)
class EventEnvelope:
    """What D3 sends to a destination. ``payload`` is the exact, unmodified outbox payload."""

    event_id: uuid.UUID
    event_kind: str  # "audit" | "custody"
    event_type: str
    aggregate_key: str
    sequence_no: int
    occurred_at: str  # ISO 8601, copied from the payload
    payload: dict[str, Any] = field(repr=False)
    payload_sha256: str  # SHA-256 of canonical_json(payload)
    source_module: str = "D3"
    source_ref: str = ""  # "cdr_d3.d3_event_outbox/<outbox_id>"
    schema: str = DELIVERY_SCHEMA


@dataclass(frozen=True)
class DeliveryReceipt:
    """Confirmation from the destination. Without a valid receipt an event is NOT delivered."""

    receipt_id: str
    event_id: uuid.UUID
    payload_sha256: str
    accepted_at: str
    duplicate: bool = False  # True when the destination already held this event


@dataclass(frozen=True)
class DestinationRecord:
    """What a destination reports it holds for an event (reconciliation lookups)."""

    event_id: uuid.UUID
    payload_sha256: str
    receipt_id: str


class DestinationError(Exception):
    """Base class. ``safe_detail`` is the only text that may be stored or logged.

    Adapters must never put payload contents, identifiers, credentials or URLs with
    secrets into ``safe_detail``.
    """

    code = "destination_error"
    permanent = False

    def __init__(self, safe_detail: str = "") -> None:
        self.safe_detail = safe_detail
        super().__init__(safe_detail or self.code)


class DestinationUnavailable(DestinationError):
    """Destination could not be reached / reported a temporary outage (retry)."""

    code = "unavailable"


class DestinationTimeout(DestinationError):
    """No answer in time; the destination MAY have stored the event (retry, idempotent)."""

    code = "timeout"


class DestinationRejected(DestinationError):
    """The destination refused the event permanently (e.g. schema/validation error)."""

    code = "rejected"
    permanent = True


class DestinationConflict(DestinationError):
    """The destination already holds this event_id with DIFFERENT content (critical)."""

    code = "conflict"
    permanent = True


@runtime_checkable
class EventDestination(Protocol):
    """Port for the shared audit (C-05) and custody (C-06) stores. PROPOSED contract.

    Contract for every adapter:
    * ``deliver`` is idempotent by ``event_id``: re-delivering the same event (same
      payload_sha256) returns a receipt with ``duplicate=True`` and must not create a second
      record; the same event_id with a different payload_sha256 raises DestinationConflict;
    * return a receipt only after the event is durably stored;
    * verify ``payload_sha256`` against the payload and reject a mismatch;
    * raise DestinationUnavailable / DestinationTimeout for temporary problems and
      DestinationRejected for permanent ones; never put sensitive data in ``safe_detail``;
    * ``lookup`` (only when ``supports_lookup``) returns the stored record or None.
    """

    name: str  # "audit" | "custody"
    supports_lookup: bool

    def deliver(self, envelope: EventEnvelope, *, timeout_seconds: float) -> DeliveryReceipt: ...

    def lookup(
        self, event_id: uuid.UUID, *, timeout_seconds: float
    ) -> DestinationRecord | None: ...


# --------------------------------------------------------------------------------------
# Security ports (Step 7, Stage 7.1): identity (C-10), authorization (C-15), case access
# (C-09). All contracts PROPOSED; no production adapter exists until they are FINAL.
# --------------------------------------------------------------------------------------

_SAFE_DETAIL_PATTERN = re.compile(r"^[A-Za-z0-9 _.,:;()-]{1,120}$")
_LONGEST_SAFE_WORD = 40  # longer unbroken runs look like tokens / keys and are discarded


def _sanitise_safe_detail(detail: object) -> str:
    """Keep only short, plain diagnostic text; anything token-like is dropped entirely."""
    if not isinstance(detail, str) or not _SAFE_DETAIL_PATTERN.fullmatch(detail):
        return ""
    if any(len(word) > _LONGEST_SAFE_WORD for word in re.split(r"[ ,;:()]", detail)):
        return ""
    return detail


class SecurityPortError(Exception):
    """Base class for identity / authorization / case-access port failures.

    Every such error means **deny** (never allow). ``safe_detail`` is the only text that may
    be logged; it is sanitised so that credentials, token contents, secrets or long opaque
    strings can never be carried in it (they are replaced by an empty detail).
    """

    code = "security_error"

    def __init__(self, safe_detail: str = "") -> None:
        self.safe_detail = _sanitise_safe_detail(safe_detail)
        super().__init__(self.safe_detail or self.code)


class InvalidCredentials(SecurityPortError):
    """Missing, malformed, expired, wrong-audience or revoked credential (later: HTTP 401)."""

    code = "invalid_credentials"


class SecurityUnavailable(SecurityPortError):
    """The security service could not decide now (later: HTTP 503). Never treated as allow."""

    code = "unavailable"


class SecurityTimeout(SecurityUnavailable):
    """No answer within ``timeout_seconds``. Never treated as allow."""

    code = "timeout"


@runtime_checkable
class IdentityProvider(Protocol):
    """Port for the shared identity service (contract C-10, PROPOSED).

    Contract for every adapter:
    * derive the principal ONLY from verifiable ``credentials`` (signature / introspection /
      mTLS - format is decision D-01); never from user-name headers or request-body fields;
    * raise ``InvalidCredentials`` for missing, malformed, expired, not-yet-valid,
      wrong-issuer, wrong-audience or revoked credentials;
    * raise ``SecurityUnavailable`` / ``SecurityTimeout`` when it cannot verify now;
    * never return a principal on error, never return ``None``;
    * never log or put credential material into exceptions.
    """

    def authenticate(
        self, credentials: RequestCredentials, *, timeout_seconds: float
    ) -> Principal: ...


@runtime_checkable
class AuthorizationService(Protocol):
    """Port for the shared authorization decision service (contract C-15, PROPOSED).

    The shared platform owns roles, permissions and their assignment; D3 only asks whether
    ``request.principal`` may perform ``request.operation`` on ``request.resource``.
    Contract: return an ``AuthorizationDecision`` whose ``request`` is exactly the given
    request; map anything that is not an explicit allow to DENY (``effect_from_provider``);
    raise ``SecurityUnavailable`` / ``SecurityTimeout`` when no decision can be obtained.
    """

    def decide(
        self, request: AuthorizationRequest, *, timeout_seconds: float
    ) -> AuthorizationDecision: ...


@runtime_checkable
class CaseAccessService(Protocol):
    """Port for the shared case-management service (contract C-09, PROPOSED).

    D3 keeps no case-membership data. Contract: return a ``CaseAccessDecision`` whose
    ``request`` is exactly the given request; anything that is not an explicit allow is
    DENY; raise ``SecurityUnavailable`` / ``SecurityTimeout`` when no decision is possible.
    """

    def check_case(
        self, request: CaseAccessRequest, *, timeout_seconds: float
    ) -> CaseAccessDecision: ...
