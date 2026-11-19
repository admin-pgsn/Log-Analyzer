"""Upload rejection codes. Messages never contain file names, contents or identifiers."""

from __future__ import annotations

from enum import StrEnum


class RejectionCode(StrEnum):
    # Pre-checks (nothing is stored)
    FILENAME_MISSING = "filename_missing"
    FILENAME_TOO_LONG = "filename_too_long"
    FILENAME_INVALID_CHARACTERS = "filename_invalid_characters"
    FILENAME_PATH_NOT_ALLOWED = "filename_path_not_allowed"
    FILENAME_RESERVED = "filename_reserved"
    FILENAME_EXTENSION_MISSING = "filename_extension_missing"
    FILENAME_DOUBLE_EXTENSION = "filename_double_extension"
    EXTENSION_NOT_ALLOWED = "extension_not_allowed"
    DECLARED_MEDIA_TYPE_NOT_ALLOWED = "declared_media_type_not_allowed"
    DECLARED_SIZE_TOO_LARGE = "declared_size_too_large"
    # Content validation (bytes are stored and preserved; file is rejected in quarantine)
    EMPTY_FILE = "empty_file"
    CONTENT_TYPE_MISMATCH = "content_type_mismatch"
    INVALID_ENCODING = "invalid_encoding"
    BINARY_CONTENT = "binary_content"
    LINE_TOO_LONG = "line_too_long"
    MALFORMED_CSV = "malformed_csv"
    NO_DATA_ROWS = "no_data_rows"
    TOO_MANY_COLUMNS = "too_many_columns"
    INCONSISTENT_COLUMN_COUNT = "inconsistent_column_count"
    MALFORMED_XLSX = "malformed_xlsx"
    NOT_AN_XLSX_WORKBOOK = "not_an_xlsx_workbook"
    TOO_MANY_ENTRIES = "too_many_entries"
    ZIP_BOMB_SUSPECTED = "zip_bomb_suspected"
    ZIP_PATH_TRAVERSAL = "zip_path_traversal"
    ENCRYPTED_CONTENT = "encrypted_content"
    MACRO_CONTENT = "macro_content"
    EMBEDDED_OBJECTS = "embedded_objects"


PRECHECK_CODES = frozenset(
    {
        RejectionCode.FILENAME_MISSING,
        RejectionCode.FILENAME_TOO_LONG,
        RejectionCode.FILENAME_INVALID_CHARACTERS,
        RejectionCode.FILENAME_PATH_NOT_ALLOWED,
        RejectionCode.FILENAME_RESERVED,
        RejectionCode.FILENAME_EXTENSION_MISSING,
        RejectionCode.FILENAME_DOUBLE_EXTENSION,
        RejectionCode.EXTENSION_NOT_ALLOWED,
        RejectionCode.DECLARED_MEDIA_TYPE_NOT_ALLOWED,
        RejectionCode.DECLARED_SIZE_TOO_LARGE,
    }
)


class UploadRejected(Exception):
    """An upload was refused before anything was stored (pre-check)."""

    def __init__(self, code: RejectionCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
