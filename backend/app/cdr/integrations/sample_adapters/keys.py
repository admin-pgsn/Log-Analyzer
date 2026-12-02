"""DEV-ONLY local key provider (adapter key ``dev_local`` for port ``key_provider``).

Stand-in for the PROPOSED platform key management contract (C-11). Keys are SAMPLE test
keys held in a local JSON keyring file labelled ``SAMPLE-D3-v1``; they must never protect
real data. Behaviour mirrors what the production adapter must provide:

* wrap/unwrap with AES-256 Key Wrap (RFC 3394) - integrity-protected and nonce-free;
* HMAC-SHA-256 with a per-context derived key (HKDF-SHA-256, info = purpose + context);
* key versions: one active version per purpose, retired versions remain usable for
  unwrap/verify;
* key material is never returned to callers and never appears in repr/str/errors.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
from collections.abc import Mapping
from pathlib import Path

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from cryptography.hazmat.primitives.keywrap import (
    InvalidUnwrap,
    aes_key_unwrap,
    aes_key_wrap,
)

from app.cdr.core.location_config import Environment, Settings
from app.cdr.integrations.ports import (
    KEY_VERSION_PATTERN,
    MAC_PURPOSES,
    WRAP_PURPOSES,
    KeyProviderError,
    KeyPurpose,
    KeyPurposeMismatch,
    KeyUnwrapError,
    KeyVersionNotFound,
    MacResult,
    WrappedKey,
)
from app.cdr.integrations.sample_adapters import SAMPLE_DATASET

KEY_BYTES = 32
HKDF_INFO_PREFIX = b"d3-hmac-v1|"
KEYRING_WARNING = "DEV-ONLY SAMPLE test keys. Never use for real data or in production."


class LocalDevKeyProvider:
    """DEV-ONLY implementation of the KeyProvider port."""

    def __init__(
        self,
        keys: Mapping[KeyPurpose, Mapping[str, bytes]],
        active: Mapping[KeyPurpose, str],
    ) -> None:
        self._keys: dict[KeyPurpose, dict[str, bytes]] = {}
        self._active: dict[KeyPurpose, str] = {}
        for purpose in KeyPurpose:
            versions = dict(keys.get(purpose, {}))
            if not versions:
                raise KeyProviderError(f"keyring has no keys for purpose {purpose.value}")
            for version, material in versions.items():
                if not KEY_VERSION_PATTERN.fullmatch(version):
                    raise KeyProviderError(f"invalid key version label {version!r}")
                if len(material) != KEY_BYTES:
                    raise KeyProviderError(f"key {version} must be {KEY_BYTES} bytes")
            if active.get(purpose) not in versions:
                raise KeyProviderError(f"active version for {purpose.value} is not in keyring")
            self._keys[purpose] = versions
            self._active[purpose] = active[purpose]

    def __repr__(self) -> str:
        return f"LocalDevKeyProvider(DEV-ONLY, active={dict(self._active)}, material=<redacted>)"

    __str__ = __repr__

    # ------------------------------------------------------------------ port methods
    def active_version(self, purpose: KeyPurpose) -> str:
        return self._active[purpose]

    def versions(self, purpose: KeyPurpose) -> tuple[str, ...]:
        active = self._active[purpose]
        return (active, *sorted(v for v in self._keys[purpose] if v != active))

    def wrap_key(self, purpose: KeyPurpose, key_material: bytes) -> WrappedKey:
        if purpose not in WRAP_PURPOSES:
            raise KeyPurposeMismatch(f"purpose {purpose.value} cannot wrap keys")
        if len(key_material) != KEY_BYTES:
            raise KeyProviderError(f"data keys must be {KEY_BYTES} bytes")
        version = self._active[purpose]
        ciphertext = aes_key_wrap(self._material(purpose, version), key_material)
        return WrappedKey(purpose=purpose, key_version=version, ciphertext=ciphertext)

    def unwrap_key(self, wrapped: WrappedKey) -> bytes:
        if wrapped.purpose not in WRAP_PURPOSES:
            raise KeyPurposeMismatch(f"purpose {wrapped.purpose.value} cannot unwrap keys")
        kek = self._material(wrapped.purpose, wrapped.key_version)
        try:
            return aes_key_unwrap(kek, wrapped.ciphertext)
        except InvalidUnwrap as exc:
            raise KeyUnwrapError(
                f"wrapped key failed integrity check (version {wrapped.key_version})"
            ) from exc

    def hmac_sha256(
        self,
        purpose: KeyPurpose,
        message: bytes,
        *,
        context: bytes,
        key_version: str | None = None,
    ) -> MacResult:
        if purpose not in MAC_PURPOSES:
            raise KeyPurposeMismatch(f"purpose {purpose.value} cannot compute HMACs")
        if not context:
            raise KeyProviderError("an HMAC context is required")
        version = key_version or self._active[purpose]
        derived = HKDF(
            algorithm=hashes.SHA256(),
            length=KEY_BYTES,
            salt=None,
            info=HKDF_INFO_PREFIX + purpose.value.encode() + b"|" + context,
        ).derive(self._material(purpose, version))
        digest = hmac.new(derived, message, hashlib.sha256).digest()
        return MacResult(key_version=version, digest=digest)

    # ------------------------------------------------------------------ internals
    def _material(self, purpose: KeyPurpose, version: str) -> bytes:
        try:
            return self._keys[purpose][version]
        except KeyError:
            raise KeyVersionNotFound(
                f"key version {version!r} not found for purpose {purpose.value}"
            ) from None


# ---------------------------------------------------------------------- keyring files
def generate_keyring() -> dict:
    """New random SAMPLE keyring (one version per purpose), as a JSON-serialisable dict."""
    purposes = {}
    for purpose in KeyPurpose:
        version = f"{SAMPLE_DATASET}-{purpose.value}-k1"
        purposes[purpose.value] = {
            "active": version,
            "keys": {version: base64.b64encode(os.urandom(KEY_BYTES)).decode()},
        }
    return {"dataset": SAMPLE_DATASET, "warning": KEYRING_WARNING, "purposes": purposes}


def provider_from_keyring(data: dict) -> LocalDevKeyProvider:
    if data.get("dataset") != SAMPLE_DATASET:
        raise KeyProviderError(
            f"refusing keyring not labelled {SAMPLE_DATASET} (DEV-ONLY provider accepts only "
            "SAMPLE test keyrings)"
        )
    keys: dict[KeyPurpose, dict[str, bytes]] = {}
    active: dict[KeyPurpose, str] = {}
    for name, entry in data.get("purposes", {}).items():
        purpose = KeyPurpose(name)
        keys[purpose] = {v: base64.b64decode(k) for v, k in entry["keys"].items()}
        active[purpose] = entry["active"]
    return LocalDevKeyProvider(keys, active)


def posix_mode_too_open(mode: int) -> bool:
    """True if group or others have any permission bit (keyring must be 0600 or stricter)."""
    return bool(mode & 0o077)


def check_keyring_permissions(path: Path) -> None:
    """POSIX: refuse keyrings readable or writable by group/others.

    Windows: ACLs are set by scripts/dev_setup.py (current user only); see docs/SECURITY.md.
    """
    if os.name != "nt" and posix_mode_too_open(path.stat().st_mode):
        raise KeyProviderError(
            f"keyring file {path.name} is accessible by group/others; run: chmod 600 <file>"
        )


def load_keyring_file(path: str | Path) -> LocalDevKeyProvider:
    keyring_path = Path(path)
    check_keyring_permissions(keyring_path)
    return provider_from_keyring(json.loads(keyring_path.read_text(encoding="utf-8")))


def build_local_key_provider(settings: Settings) -> LocalDevKeyProvider:
    """Factory used by app.cdr.integrations.loader.

    * development: requires D3_DEV_KEYRING_FILE so pseudonyms and encrypted files stay
      stable across restarts;
    * test: uses the file if configured, otherwise an ephemeral in-memory keyring;
    * production: always refused (defence in depth; safeguards and loader refuse first).
    """
    if settings.is_production:
        raise KeyProviderError("DEV-ONLY key provider refused in production")
    if settings.dev_keyring_file:
        return load_keyring_file(settings.dev_keyring_file)
    if settings.environment is Environment.TEST:
        return provider_from_keyring(generate_keyring())
    raise KeyProviderError(
        "D3_DEV_KEYRING_FILE is required in development (run scripts/dev_setup.py)"
    )
