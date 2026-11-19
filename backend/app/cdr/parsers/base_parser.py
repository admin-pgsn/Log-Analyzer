"""Common parser interface.

A parser turns one preserved source file into `ParsedRow`s: raw values keyed by the
source's own column/element names, exactly as read (as strings), with the row's
position in the file. Parsers never map, validate or normalize; that happens later in
the pipeline, so every format gets the same rules.

Adding a format (e.g. ASN.1 or IPDR) means: implement `Parser`, register it in
`app.cdr.parsers.PARSERS`, and extend the `file_format` CHECK constraint and
ALLOWED_FILE_EXTENSIONS through a migration. Until then such files are rejected at
upload and `get_parser` raises `UnsupportedFormatError`.
"""

import math
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import date, datetime, time
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class ParseOptions:
    encoding: str | None = None  # text formats; None = BOM detection, else UTF-8
    csv_delimiter: str = ","
    sheet_name: str | None = None  # Excel; None = first worksheet
    asn1_profile: str | None = None  # ASN.1: name of a profile in ASN1_PROFILE_DIR
    header_row: int = 1  # CSV/Excel: 1-based row holding the column names; rows above are skipped


@dataclass(frozen=True)
class RowIssue:
    code: str
    message: str
    source_column: str | None = None
    source_value: str | None = None


@dataclass
class ParsedRow:
    row_number: int  # 1-based position in the source (see parser docstrings)
    values: dict[str, str | None]
    issues: list[RowIssue] = field(default_factory=list)


class ParseError(Exception):
    """The file cannot be read any further (malformed, unreadable or unsupported)."""

    def __init__(self, code: str, message: str, row_number: int | None = None) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.row_number = row_number


class UnsupportedFormatError(ParseError):
    def __init__(self, file_format: str) -> None:
        super().__init__("UNSUPPORTED_FORMAT", f"No parser is implemented for '{file_format}'.")


class Parser(Protocol):
    name: str
    version: str
    row_number_definition: str

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        """Yield rows lazily; raise ParseError when the file cannot be read further."""
        ...


def normalize_header_name(name: str) -> str:
    """Key used to match a source column to a contract field: trimmed, case-folded.

    U+FEFF (byte-order mark) and zero-width characters are removed first: str.strip() does
    not treat them as whitespace, so a BOM left on the first header ("\\ufeffrecord_id")
    would otherwise never match its field."""
    return name.translate(_INVISIBLE).strip().casefold()


_INVISIBLE = {ord(c): None for c in "﻿​‌‍⁠"}


def check_header(names: list[str]) -> None:
    """Header names must be present and unique (after trimming and case-folding)."""
    seen: set[str] = set()
    for position, name in enumerate(names, start=1):
        key = normalize_header_name(name)
        if not key:
            raise ParseError("INVALID_HEADER", f"Header column {position} is empty.", 1)
        if key in seen:
            raise ParseError("INVALID_HEADER", f"Duplicate header column '{name.strip()}'.", 1)
        seen.add(key)


def cell_to_text(value: object) -> str | None:
    """Spreadsheet cell to text as displayed, without changing its meaning.

    Integral floats (Excel stores all numbers as floats) lose the trailing ".0", so a
    phone number 9000000001.0 reads as "9000000001". Dates and times use ISO 8601.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        if math.isfinite(value) and value.is_integer() and abs(value) < 1e15:
            return str(int(value))
        return repr(value)
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (date, time)):
        return value.isoformat()
    return str(value)


def is_blank(values: dict[str, str | None]) -> bool:
    return all(v is None or not str(v).strip() for v in values.values())
