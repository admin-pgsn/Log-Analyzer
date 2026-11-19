"""Hashing helpers: streaming SHA-256, canonical JSON, constant-time comparison."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any, BinaryIO


def canonical_json(value: Any) -> bytes:
    """Deterministic JSON encoding (sorted keys, no whitespace, UTF-8) for hashing."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hashes_equal(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("ascii"), b.encode("ascii"))


class HashingReader:
    """Wraps a binary stream; every byte read is also fed into a SHA-256 hash."""

    def __init__(self, stream: BinaryIO) -> None:
        self._stream = stream
        self._hash = hashlib.sha256()
        self.bytes_read = 0

    def read(self, size: int = -1) -> bytes:
        data = self._stream.read(size)
        self._hash.update(data)
        self.bytes_read += len(data)
        return data

    def hexdigest(self) -> str:
        return self._hash.hexdigest()
