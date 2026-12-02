"""Filename validation and safe handling.

The client-supplied file name is treated as untrusted metadata: it is validated, stored only
as ``original_file_name`` (never used as a path), and never written to logs or events.
Files are stored under their generated ``file_id``. Unicode names (e.g. Nepali) are allowed.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.cdr.intake.errors import RejectionCode, UploadRejected

MAX_FILENAME_CHARS = 255
MAX_FILENAME_BYTES = 255 * 4

# C0/C1 controls, DEL, and bidirectional/zero-width formatting characters that can disguise
# an extension (for example U+202E RIGHT-TO-LEFT OVERRIDE). Built from code points so that
# no invisible characters appear in this source file.
_FORBIDDEN_RANGES = (
    (0x0000, 0x001F),  # C0 controls
    (0x007F, 0x009F),  # DEL and C1 controls
    (0x200B, 0x200F),  # zero-width characters, LRM, RLM
    (0x202A, 0x202E),  # bidirectional embeddings and overrides
    (0x2060, 0x2064),  # word joiner and invisible operators
    (0x2066, 0x2069),  # bidirectional isolates
    (0xFEFF, 0xFEFF),  # zero-width no-break space / BOM
)
_FORBIDDEN_CHARS = re.compile(
    "[" + "".join(f"{re.escape(chr(a))}-{re.escape(chr(b))}" for a, b in _FORBIDDEN_RANGES) + "]"
)
_WINDOWS_RESERVED = (
    {"CON", "PRN", "AUX", "NUL"}
    | {f"COM{i}" for i in range(1, 10)}
    | {f"LPT{i}" for i in range(1, 10)}
)
DANGEROUS_EXTENSIONS = frozenset(
    {
        "exe",
        "dll",
        "bat",
        "cmd",
        "com",
        "scr",
        "pif",
        "cpl",
        "msi",
        "msp",
        "ps1",
        "psm1",
        "vbs",
        "vbe",
        "js",
        "jse",
        "wsf",
        "wsh",
        "hta",
        "jar",
        "sh",
        "bash",
        "py",
        "pl",
        "php",
        "lnk",
        "reg",
        "html",
        "htm",
        "svg",
        "xhtml",
        "xlsm",
        "xlsb",
        "xltm",
        "xlam",
        "docm",
        "dotm",
        "pptm",
        "iso",
        "img",
        "zip",
        "rar",
        "7z",
        "gz",
        "tar",
        "cab",
    }
)
_SAFE_DOWNLOAD = re.compile(r"[^A-Za-z0-9._-]")


@dataclass(frozen=True)
class SafeFilename:
    original: str  # NFC-normalised, validated (stored as metadata only)
    extension: str  # lower case, without the dot
    download_name: str  # ASCII-only name for Content-Disposition


def _reject(code: RejectionCode, message: str) -> UploadRejected:
    return UploadRejected(code, message)


def validate_filename(name: str | None) -> SafeFilename:
    if name is None or not name.strip():
        raise _reject(RejectionCode.FILENAME_MISSING, "a file name is required")
    normalized = unicodedata.normalize("NFC", name)
    if len(normalized) > MAX_FILENAME_CHARS or len(normalized.encode()) > MAX_FILENAME_BYTES:
        raise _reject(RejectionCode.FILENAME_TOO_LONG, "the file name is too long")
    if _FORBIDDEN_CHARS.search(normalized):
        raise _reject(
            RejectionCode.FILENAME_INVALID_CHARACTERS,
            "the file name contains control or formatting characters",
        )
    if any(sep in normalized for sep in ("/", "\\", ":")) or normalized in (".", ".."):
        raise _reject(
            RejectionCode.FILENAME_PATH_NOT_ALLOWED, "the file name must not contain a path"
        )
    if normalized != normalized.strip() or normalized.endswith("."):
        raise _reject(
            RejectionCode.FILENAME_INVALID_CHARACTERS,
            "the file name must not start/end with spaces or end with a dot",
        )
    parts = normalized.split(".")
    if len(parts) < 2 or not parts[-1] or not parts[0]:
        raise _reject(
            RejectionCode.FILENAME_EXTENSION_MISSING,
            "the file name must have a name and an extension",
        )
    if parts[0].upper() in _WINDOWS_RESERVED:
        raise _reject(RejectionCode.FILENAME_RESERVED, "the file name is a reserved device name")
    extension = parts[-1].lower()
    if any(part.lower() in DANGEROUS_EXTENSIONS for part in parts[1:-1]):
        raise _reject(
            RejectionCode.FILENAME_DOUBLE_EXTENSION,
            "the file name contains a hidden executable or archive extension",
        )
    ascii_name = _SAFE_DOWNLOAD.sub("_", normalized).strip("._")
    download = ascii_name if ascii_name.lower().endswith(f".{extension}") else ""
    return SafeFilename(
        original=normalized,
        extension=extension,
        download_name=download[:120] or f"upload.{extension}",
    )
