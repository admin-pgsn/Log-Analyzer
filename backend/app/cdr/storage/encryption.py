"""D3F1 encrypted file format (D3-DESIGN, Phase 0 safeguard 2).

Authenticated encryption of evidence files with AES-256-GCM in independently authenticated
chunks (the "STREAM" construction), so files of any size can be encrypted and decrypted
while streaming, and every chunk is authenticated *before* its plaintext is released.

Keys
    * A fresh random 256-bit data encryption key (DEK) per file (``secrets.token_bytes``).
    * The DEK is wrapped by the KeyProvider (purpose ``file_encryption``); only the wrapped
      form is stored (in the file header). The raw DEK never leaves this module's functions
      and is never returned to callers.

Nonces (96 bits, unique for every encryption operation)
    nonce = random 7-byte prefix (per file) || 4-byte big-endian chunk counter || 1-byte flag
    flag = 0x01 for the final chunk, 0x00 otherwise.
    Uniqueness: the (key, nonce) pair can never repeat because each file has its own random
    DEK and, within a file, ``NonceSequence`` issues strictly increasing counters and refuses
    to issue anything after the final chunk or past 2^32 - 1 chunks.

Binding (associated data)
    Every chunk is authenticated with the full header as AAD. The header contains the
    file_id, key version, wrapped DEK, nonce prefix and chunk size. Therefore:
    * modifying any header or chunk byte        -> authentication failure;
    * reordering / duplicating chunks           -> wrong counter in nonce -> failure;
    * truncation (dropping the final chunk)     -> last-chunk flag mismatch -> failure;
    * appended data                             -> extra chunk without valid tag -> failure;
    * swapping files between file_ids           -> header file_id check -> failure.

Layout
    MAGIC "D3F1" | version u8 | chunk_size u32 | nonce_prefix 7B | kv_len u8 | key_version
    | wrapped_len u16 | wrapped_dek | file_id 16B | chunk_0 ... chunk_n
    chunk_i = AES-GCM(ciphertext of up to chunk_size bytes || 16-byte tag)
    An empty plaintext is encoded as one final chunk containing only a tag.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import struct
import uuid
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import BinaryIO

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.cdr.integrations.ports import (
    KEY_VERSION_PATTERN,
    KeyProvider,
    KeyProviderError,
    KeyPurpose,
    WrappedKey,
)
from app.cdr.storage.errors import (
    EncryptionError,
    FileDecryptionError,
    FileIntegrityError,
    FileTooLarge,
)

MAGIC = b"D3F1"
FORMAT_NAME = "D3F1"
FORMAT_VERSION = 1
DEK_BYTES = 32
TAG_BYTES = 16
NONCE_PREFIX_BYTES = 7
MAX_COUNTER = 2**32 - 1
MIN_CHUNK_BYTES = 4096
MAX_CHUNK_BYTES = 16 * 1024 * 1024
MAX_WRAPPED_KEY_BYTES = 1024
_FIXED = struct.Struct(">BI")  # version, chunk_size


@dataclass(frozen=True)
class FileHeader:
    file_id: uuid.UUID
    key_version: str
    wrapped_key: bytes = field(repr=False)
    nonce_prefix: bytes = field(repr=False)
    chunk_size: int

    def to_bytes(self) -> bytes:
        version_bytes = self.key_version.encode("ascii")
        return b"".join(
            [
                MAGIC,
                _FIXED.pack(FORMAT_VERSION, self.chunk_size),
                self.nonce_prefix,
                struct.pack(">B", len(version_bytes)),
                version_bytes,
                struct.pack(">H", len(self.wrapped_key)),
                self.wrapped_key,
                self.file_id.bytes,
            ]
        )

    @classmethod
    def read_from(cls, stream: BinaryIO) -> tuple[FileHeader, bytes]:
        raw = bytearray()

        def take(n: int) -> bytes:
            data = _read_exact(stream, n)
            if len(data) != n:
                raise FileIntegrityError("file header is truncated")
            raw.extend(data)
            return data

        if take(4) != MAGIC:
            raise FileIntegrityError("not a D3F1 encrypted file")
        version, chunk_size = _FIXED.unpack(take(_FIXED.size))
        if version != FORMAT_VERSION:
            raise FileIntegrityError(f"unsupported D3F1 version {version}")
        if not MIN_CHUNK_BYTES <= chunk_size <= MAX_CHUNK_BYTES:
            raise FileIntegrityError("invalid chunk size in header")
        nonce_prefix = take(NONCE_PREFIX_BYTES)
        (kv_len,) = struct.unpack(">B", take(1))
        try:
            key_version = take(kv_len).decode("ascii")
        except UnicodeDecodeError:
            raise FileIntegrityError("invalid key version in header") from None
        if not KEY_VERSION_PATTERN.fullmatch(key_version):
            raise FileIntegrityError("invalid key version in header")
        (wrapped_len,) = struct.unpack(">H", take(2))
        if not 0 < wrapped_len <= MAX_WRAPPED_KEY_BYTES:
            raise FileIntegrityError("invalid wrapped key length in header")
        wrapped = take(wrapped_len)
        file_id = uuid.UUID(bytes=take(16))
        header = cls(file_id, key_version, wrapped, nonce_prefix, chunk_size)
        return header, bytes(raw)


class NonceSequence:
    """Issues unique chunk nonces for one file; never repeats and never reuses after final."""

    def __init__(self, prefix: bytes) -> None:
        if len(prefix) != NONCE_PREFIX_BYTES:
            raise EncryptionError("nonce prefix must be 7 bytes")
        self._prefix = prefix
        self._next_counter = 0
        self._finished = False

    def next(self, *, last: bool) -> bytes:
        if self._finished:
            raise EncryptionError("nonce sequence already finished; refusing to issue a nonce")
        if self._next_counter > MAX_COUNTER:
            raise EncryptionError("nonce counter exhausted")
        nonce = chunk_nonce(self._prefix, self._next_counter, last=last)
        self._next_counter += 1
        self._finished = last
        return nonce


def chunk_nonce(prefix: bytes, counter: int, *, last: bool) -> bytes:
    return prefix + counter.to_bytes(4, "big") + (b"\x01" if last else b"\x00")


@dataclass(frozen=True)
class EncryptionResult:
    size_bytes: int
    content_sha256: str
    ciphertext_sha256: str
    key_version: str
    chunk_count: int


def encrypt_stream(
    source: Iterable[bytes],
    sink: BinaryIO,
    *,
    file_id: uuid.UUID,
    key_provider: KeyProvider,
    chunk_size: int,
    max_bytes: int,
) -> EncryptionResult:
    """Encrypt ``source`` into ``sink``. Raises FileTooLarge when ``max_bytes`` is exceeded."""
    if not MIN_CHUNK_BYTES <= chunk_size <= MAX_CHUNK_BYTES:
        raise EncryptionError("chunk size out of range")
    dek = secrets.token_bytes(DEK_BYTES)
    wrapped = key_provider.wrap_key(KeyPurpose.FILE_ENCRYPTION, dek)
    header = FileHeader(
        file_id=file_id,
        key_version=wrapped.key_version,
        wrapped_key=wrapped.ciphertext,
        nonce_prefix=secrets.token_bytes(NONCE_PREFIX_BYTES),
        chunk_size=chunk_size,
    )
    header_bytes = header.to_bytes()
    aead = AESGCM(dek)
    del dek  # drop the reference; Python cannot securely wipe memory (documented limitation)
    nonces = NonceSequence(header.nonce_prefix)
    plain_hash, cipher_hash = hashlib.sha256(), hashlib.sha256()
    total = 0
    chunks = 0

    def emit(chunk: bytes, *, last: bool) -> None:
        nonlocal chunks
        ciphertext = aead.encrypt(nonces.next(last=last), chunk, header_bytes)
        sink.write(ciphertext)
        cipher_hash.update(ciphertext)
        chunks += 1

    sink.write(header_bytes)
    cipher_hash.update(header_bytes)
    buffer = bytearray()
    for piece in source:
        if not piece:
            continue
        total += len(piece)
        if total > max_bytes:
            raise FileTooLarge(f"file exceeds the maximum of {max_bytes} bytes")
        plain_hash.update(piece)
        buffer.extend(piece)
        # Keep at least one byte buffered so the final chunk is known before it is sealed.
        while len(buffer) > chunk_size:
            emit(bytes(buffer[:chunk_size]), last=False)
            del buffer[:chunk_size]
    emit(bytes(buffer), last=True)
    return EncryptionResult(
        size_bytes=total,
        content_sha256=plain_hash.hexdigest(),
        ciphertext_sha256=cipher_hash.hexdigest(),
        key_version=header.key_version,
        chunk_count=chunks,
    )


@dataclass
class VerificationPin:
    """Exact bytes observed during verification, used to pin a later read to that version.

    ``header`` is the raw header; ``record_digests`` holds SHA-256 of every encrypted record.
    """

    header: bytes = b""
    record_digests: list[bytes] = field(default_factory=list)


def decrypt_stream(
    stream: BinaryIO,
    *,
    expected_file_id: uuid.UUID,
    key_provider: KeyProvider,
    record_into: VerificationPin | None = None,
    pinned_to: VerificationPin | None = None,
) -> Iterator[bytes]:
    """Yield authenticated plaintext chunks. Raises FileIntegrityError / FileDecryptionError.

    Each chunk is authenticated before it is yielded. Whole-file integrity (no truncation,
    no reordering) is guaranteed once the iterator finishes without error.

    ``record_into``: collect the header bytes and per-record digests (verification pass).
    ``pinned_to``: require the header and every record to be byte-identical to a previous
    verification BEFORE decrypting/releasing it (streaming pass). This defeats replacement
    of the file contents between verification and streaming, even with another validly
    encrypted file for the same file_id.
    """
    header, header_bytes = FileHeader.read_from(stream)
    if pinned_to is not None and not hmac.compare_digest(header_bytes, pinned_to.header):
        raise FileIntegrityError("file changed between verification and streaming (header)")
    if record_into is not None:
        record_into.header = header_bytes
        record_into.record_digests.clear()
    if header.file_id != expected_file_id:
        raise FileIntegrityError("file header belongs to a different file_id")
    try:
        dek = key_provider.unwrap_key(
            WrappedKey(KeyPurpose.FILE_ENCRYPTION, header.key_version, header.wrapped_key)
        )
    except KeyProviderError as exc:
        raise FileDecryptionError(f"cannot unwrap data key: {exc}") from None
    aead = AESGCM(dek)
    del dek
    record_size = header.chunk_size + TAG_BYTES
    counter = 0
    current = _read_exact(stream, record_size)
    while True:
        if len(current) < TAG_BYTES:
            raise FileIntegrityError(f"chunk {counter} is truncated")
        following = _read_exact(stream, record_size)
        last = len(following) == 0
        if not last and len(current) != record_size:
            raise FileIntegrityError(f"chunk {counter} has an invalid length")
        digest = hashlib.sha256(current).digest()
        if pinned_to is not None:
            expected = pinned_to.record_digests
            if counter >= len(expected) or not hmac.compare_digest(digest, expected[counter]):
                raise FileIntegrityError(
                    f"file changed between verification and streaming (chunk {counter})"
                )
            if last and counter != len(expected) - 1:
                raise FileIntegrityError("file changed between verification and streaming (length)")
        if record_into is not None:
            record_into.record_digests.append(digest)
        try:
            plaintext = aead.decrypt(
                chunk_nonce(header.nonce_prefix, counter, last=last), current, header_bytes
            )
        except InvalidTag:
            raise FileIntegrityError(f"chunk {counter} failed authentication") from None
        yield plaintext
        if last:
            return
        counter += 1
        if counter > MAX_COUNTER:
            raise FileIntegrityError("too many chunks")
        current = following


def _read_exact(stream: BinaryIO, size: int) -> bytes:
    parts, remaining = [], size
    while remaining > 0:
        data = stream.read(remaining)
        if not data:
            break
        parts.append(data)
        remaining -= len(data)
    return b"".join(parts)
