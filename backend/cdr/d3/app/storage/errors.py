"""Storage errors. Messages never contain file contents, keys or identifiers."""

from __future__ import annotations


class StorageError(Exception):
    pass


class EncryptionError(StorageError):
    """Encryption could not be performed safely (for example nonce sequence exhausted)."""


class FileTooLarge(StorageError):
    pass


class UploadInterrupted(StorageError):
    """The source stream failed before the upload was complete."""


class FileIntegrityError(StorageError):
    """Stored bytes do not match their recorded hashes or fail authentication."""


class FileDecryptionError(FileIntegrityError):
    """The data key could not be unwrapped (wrong key, unknown key version, tampered key)."""


class FileMissing(StorageError):
    """A file recorded in the database is not present on disk."""


class FileNotFoundInStore(StorageError):
    """No database record exists for the requested file_id."""


class InvalidFileState(StorageError):
    """The requested operation is not allowed in the file's current lifecycle state."""


class ReconciliationAlreadyRunning(StorageError):
    pass


class ReleaseDenied(StorageError):
    """A quarantined file may not be released (policy conditions not met)."""
