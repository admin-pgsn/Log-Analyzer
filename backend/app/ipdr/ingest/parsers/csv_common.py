"""Shared CSV handling: header validation and per-line parsing that keeps the raw text for rejects.

Each physical line is one record; quoted fields with embedded newlines are not supported (none of
the documented formats use them).
"""
from __future__ import annotations

import csv
from collections.abc import Iterable, Iterator

from app.ipdr.ingest.base import ParseError


def rows(lines: Iterable[str], required: list[str]) -> Iterator[tuple[int, str, dict[str, str] | None]]:
    """Yield (line number, raw line, {column: value} or None when the column count is wrong)."""
    it = iter(enumerate(lines, start=1))
    header = None
    for n, raw in it:
        if raw.strip():
            header = next(csv.reader([raw.rstrip("\r\n")]))
            break
    if header is None:
        raise ParseError("file is empty (no header row)")
    header = [h.strip() for h in header]
    missing = [c for c in required if c not in header]
    if missing:
        raise ParseError(f"missing required columns: {', '.join(missing)}")
    if len(set(header)) != len(header):
        raise ParseError("duplicate column names in header")
    for n, raw in it:
        line = raw.rstrip("\r\n")
        if not line.strip():
            continue
        fields = next(csv.reader([line]))
        yield n, line, dict(zip(header, fields)) if len(fields) == len(header) else None
