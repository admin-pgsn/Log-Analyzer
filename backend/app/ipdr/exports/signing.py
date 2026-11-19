"""Ed25519 signing of export manifests (SEC-13). Prototype key handling, see README L-40.

* Private key: PEM (PKCS#8, unencrypted) at ``EXPORT_SIGNING_KEY`` (default ``data/keys/export_signing_ed25519.pem``,
  git-ignored). The public key is written next to it as ``*.pub.pem`` and copied into every package.
* Key fingerprint: SHA-256 of the raw 32-byte public key (hex), recorded in the manifest and the DB.
* Signature: Ed25519 over the exact bytes of ``manifest.json``, stored base64 in ``manifest.sig``.

Stage 4 replaces the file key with an HSM/PKI-backed key and RFC 3161 timestamps (ARCHITECTURE §7.3).
"""
from __future__ import annotations

import base64
import hashlib
from pathlib import Path

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey


class SigningError(RuntimeError):
    pass


def public_path(private_path: Path) -> Path:
    p = Path(private_path)
    return p.with_name(p.stem + ".pub.pem")


def ensure_key(private_path: Path) -> tuple[Ed25519PrivateKey, bool]:
    """Load the signing key, creating it (and its public half) if absent. Returns (key, created)."""
    p = Path(private_path)
    if p.exists():
        key = serialization.load_pem_private_key(p.read_bytes(), password=None)
        if not isinstance(key, Ed25519PrivateKey):
            raise SigningError(f"{p} is not an Ed25519 private key")
        return key, False
    p.parent.mkdir(parents=True, exist_ok=True)
    key = Ed25519PrivateKey.generate()
    p.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                    serialization.NoEncryption()))
    public_path(p).write_bytes(public_pem(key.public_key()))
    return key, True


def public_pem(pub: Ed25519PublicKey) -> bytes:
    return pub.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


def load_public(pem: bytes) -> Ed25519PublicKey:
    key = serialization.load_pem_public_key(pem)
    if not isinstance(key, Ed25519PublicKey):
        raise SigningError("not an Ed25519 public key")
    return key


def fingerprint(pub: Ed25519PublicKey) -> str:
    return hashlib.sha256(pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)).hexdigest()


def sign(key: Ed25519PrivateKey, data: bytes) -> str:
    return base64.b64encode(key.sign(data)).decode()


def verify(pub: Ed25519PublicKey, data: bytes, signature_b64: str) -> bool:
    try:
        pub.verify(base64.b64decode(signature_b64.strip(), validate=True), data)
        return True
    except (InvalidSignature, ValueError):
        return False
