"""Content validation of quarantined uploads (never executes or renders anything).

* The real type is detected from the bytes (magic numbers); extension and client MIME type
  are never trusted.
* CSV: strict UTF-8 (optional BOM), no NUL/control bytes, bounded line length and column
  count, consistent column count, parseable quoting. Formula-like cells are reported as a
  warning (relevant when data is exported to spreadsheets later).
* XLSX: inspected structurally as a ZIP in memory (bounded by the XLSX size limit), with
  zip-bomb, path-traversal, encryption, macro and embedded-object checks. XML is NOT parsed
  here (Phase 1 will use a hardened parser).

Validation reads the plaintext from a verified quarantine stream; nothing is written to disk.
"""

from __future__ import annotations

import codecs
import csv
import io
import re
import zipfile
import zlib
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from itertools import chain

from app.cdr.intake.errors import RejectionCode
from app.cdr.intake.policy import FileTypeRule, UploadPolicy

_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"PK\x03\x04", "zip"),
    (b"PK\x05\x06", "zip"),
    (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "ole_compound_document"),
    (b"%PDF", "pdf"),
    (b"MZ", "windows_executable"),
    (b"\x7fELF", "elf_executable"),
    (b"\xca\xfe\xba\xbe", "java_class_or_macho"),
    (b"\x1f\x8b", "gzip"),
    (b"Rar!", "rar"),
    (b"7z\xbc\xaf\x27\x1c", "7z"),
    (b"#!", "script"),
)
_MARKUP = (b"<html", b"<!doctype html", b"<script", b"<svg", b"<?xml", b"<?php")
# Errors zipfile/zlib can raise for corrupted or unsupported archives (RuntimeError: encrypted
# member; NotImplementedError: unsupported compression; EOFError: truncated stream).
_ZIP_DECODE_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    NotImplementedError,
    RuntimeError,
    ValueError,
    OSError,
)
_CONTROL = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_BOM = chr(0xFEFF)  # UTF-8 byte order mark, decoded
_FORMULA_PREFIX = ("=", "+", "@", "\t", "\r")


@dataclass
class ValidationReport:
    passed: bool
    detected_kind: str | None = None
    detected_media_type: str | None = None
    failure_code: str | None = None
    failure_message: str | None = None
    findings: list[dict] = field(default_factory=list)
    metrics: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "passed": self.passed,
            "detected_kind": self.detected_kind,
            "detected_media_type": self.detected_media_type,
            "failure_code": self.failure_code,
            "failure_message": self.failure_message,
            "findings": self.findings,
            "metrics": self.metrics,
            "policy_version": "d3-upload-policy-v1",
        }


class _Reject(Exception):
    def __init__(self, code: RejectionCode, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def detect_kind(head: bytes) -> str:
    for signature, kind in _SIGNATURES:
        if head.startswith(signature):
            return kind
    lowered = head.lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if any(lowered.startswith(marker) for marker in _MARKUP):
        return "markup"
    if b"\x00" in head:
        return "unknown_binary"
    return "text"


class ContentValidator:
    def __init__(self, policy: UploadPolicy) -> None:
        self._policy = policy

    def validate(self, rule: FileTypeRule, chunks: Iterable[bytes], size: int) -> ValidationReport:
        report = ValidationReport(passed=False, metrics={"size_bytes": size})
        try:
            if size == 0:
                raise _Reject(RejectionCode.EMPTY_FILE, "the file is empty")
            iterator = iter(chunks)
            head, consumed = self._peek(iterator)
            report.detected_kind = detect_kind(head)
            expected = "text" if rule.kind == "csv" else "zip"
            if report.detected_kind != expected:
                raise _Reject(
                    RejectionCode.CONTENT_TYPE_MISMATCH,
                    f"content is {report.detected_kind}, not {rule.kind}",
                )
            stream = chain(consumed, iterator)
            if rule.kind == "csv":
                self._validate_csv(stream, report)
            else:
                self._validate_xlsx(stream, size, report)
            report.detected_media_type = rule.detected_media_type
            report.passed = True
        except _Reject as rejection:
            report.failure_code = rejection.code.value
            report.failure_message = rejection.message
        return report

    @staticmethod
    def _peek(iterator: Iterator[bytes], wanted: int = 512) -> tuple[bytes, list[bytes]]:
        consumed: list[bytes] = []
        total = 0
        for chunk in iterator:
            consumed.append(chunk)
            total += len(chunk)
            if total >= wanted:
                break
        return b"".join(consumed)[:wanted], consumed

    # ------------------------------------------------------------------ CSV
    def _csv_lines(self, chunks: Iterable[bytes], metrics: dict) -> Iterator[str]:
        decoder = codecs.getincrementaldecoder("utf-8")("strict")
        pending = ""
        first = True
        max_line = self._policy.csv_max_line_bytes

        def emit(line: str) -> str:
            if len(line.encode("utf-8")) > max_line:
                raise _Reject(RejectionCode.LINE_TOO_LONG, f"a line exceeds {max_line} bytes")
            return line + "\n"

        for chunk in chunks:
            if b"\x00" in chunk:
                raise _Reject(RejectionCode.BINARY_CONTENT, "the file contains NUL bytes")
            try:
                text = decoder.decode(chunk)
            except UnicodeDecodeError:
                raise _Reject(
                    RejectionCode.INVALID_ENCODING, "the file is not valid UTF-8"
                ) from None
            if first and text:
                if text.startswith(_BOM):
                    metrics["utf8_bom"] = True
                    text = text[1:]
                first = False
            if _CONTROL.search(text):
                raise _Reject(RejectionCode.BINARY_CONTENT, "the file contains control characters")
            pending += text
            *lines, pending = pending.split("\n")
            for line in lines:
                yield emit(line)
            if len(pending.encode("utf-8")) > max_line:
                raise _Reject(RejectionCode.LINE_TOO_LONG, f"a line exceeds {max_line} bytes")
        try:
            pending += decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            raise _Reject(RejectionCode.INVALID_ENCODING, "the file is not valid UTF-8") from None
        if pending:
            yield emit(pending)

    def _validate_csv(self, chunks: Iterable[bytes], report: ValidationReport) -> None:
        rows = 0
        columns: int | None = None
        formula_like = 0
        reader = csv.reader(self._csv_lines(chunks, report.metrics), strict=True)
        try:
            for row in reader:
                if not row or all(cell.strip() == "" for cell in row):
                    continue
                rows += 1
                if len(row) > self._policy.csv_max_columns:
                    raise _Reject(
                        RejectionCode.TOO_MANY_COLUMNS,
                        f"a row has more than {self._policy.csv_max_columns} columns",
                    )
                if columns is None:
                    columns = len(row)
                elif len(row) != columns:
                    raise _Reject(
                        RejectionCode.INCONSISTENT_COLUMN_COUNT,
                        f"record {rows} has {len(row)} columns, expected {columns}",
                    )
                formula_like += sum(1 for cell in row if _formula_like(cell))
        except csv.Error as exc:
            raise _Reject(RejectionCode.MALFORMED_CSV, f"CSV structure error: {exc}") from None
        if rows == 0:
            raise _Reject(RejectionCode.NO_DATA_ROWS, "the file contains no rows")
        report.metrics.update({"records": rows, "columns": columns})
        if formula_like:
            report.findings.append(
                {
                    "code": "formula_like_cells",
                    "severity": "warning",
                    "message": f"{formula_like} cell(s) start with =, +, @ or similar",
                }
            )

    # ------------------------------------------------------------------ XLSX
    def _validate_xlsx(self, chunks: Iterable[bytes], size: int, report: ValidationReport) -> None:
        policy = self._policy
        data = b"".join(chunks)
        try:
            archive = zipfile.ZipFile(io.BytesIO(data))
        except _ZIP_DECODE_ERRORS:
            raise _Reject(
                RejectionCode.MALFORMED_XLSX, "the file is not a valid ZIP container"
            ) from None
        with archive:
            infos = archive.infolist()
            if len(infos) > policy.xlsx_max_entries:
                raise _Reject(RejectionCode.TOO_MANY_ENTRIES, "the workbook has too many parts")
            declared_total = sum(i.file_size for i in infos)
            if declared_total > policy.xlsx_max_uncompressed_bytes:
                raise _Reject(RejectionCode.ZIP_BOMB_SUSPECTED, "uncompressed size is too large")
            names = set()
            for info in infos:
                name = info.filename
                parts = name.replace("\\", "/").split("/")
                if name.startswith("/") or "\\" in name or ".." in parts or ":" in name:
                    raise _Reject(
                        RejectionCode.ZIP_PATH_TRAVERSAL, "the workbook contains unsafe paths"
                    )
                if info.flag_bits & 0x1:
                    raise _Reject(RejectionCode.ENCRYPTED_CONTENT, "the workbook is encrypted")
                ratio = info.file_size / max(info.compress_size, 1)
                if (
                    info.file_size > policy.xlsx_ratio_min_entry_bytes
                    and ratio > policy.xlsx_max_compression_ratio
                ):
                    raise _Reject(RejectionCode.ZIP_BOMB_SUSPECTED, "compression ratio too high")
                names.add(name.lower())
            if "[content_types].xml" not in names or "xl/workbook.xml" not in names:
                raise _Reject(RejectionCode.NOT_AN_XLSX_WORKBOOK, "required workbook parts missing")
            if any(n.endswith("vbaproject.bin") or n.startswith("xl/macrosheets/") for n in names):
                raise _Reject(RejectionCode.MACRO_CONTENT, "the workbook contains macros")
            if any(n.startswith(("xl/embeddings/", "xl/activex/")) for n in names):
                raise _Reject(
                    RejectionCode.EMBEDDED_OBJECTS, "the workbook contains embedded objects"
                )
            content_types = next(i for i in infos if i.filename.lower() == "[content_types].xml")
            if content_types.file_size > 1024 * 1024:
                raise _Reject(RejectionCode.ZIP_BOMB_SUSPECTED, "content types part too large")
            actual_total = 0
            try:  # every decompression error is a malformed file, never an unhandled crash
                if b"macroenabled" in archive.read(content_types).lower():
                    raise _Reject(RejectionCode.MACRO_CONTENT, "the workbook is macro-enabled")
                for info in infos:  # decompress with hard caps (zip-bomb protection)
                    with archive.open(info) as member:
                        read = 0
                        while block := member.read(65_536):
                            read += len(block)
                            actual_total += len(block)
                            if (
                                read > info.file_size
                                or actual_total > policy.xlsx_max_uncompressed_bytes
                            ):
                                raise _Reject(
                                    RejectionCode.ZIP_BOMB_SUSPECTED,
                                    "decompressed data exceeds declared size",
                                )
            except _ZIP_DECODE_ERRORS:
                raise _Reject(
                    RejectionCode.MALFORMED_XLSX, "a workbook part is corrupted"
                ) from None
            if any(n.startswith("xl/externallinks/") for n in names):
                report.findings.append(
                    {
                        "code": "external_links",
                        "severity": "warning",
                        "message": "the workbook references external workbooks",
                    }
                )
            report.metrics.update({"zip_entries": len(infos), "uncompressed_bytes": actual_total})


def _formula_like(cell: str) -> bool:
    if not cell:
        return False
    if cell.startswith(_FORMULA_PREFIX):
        return True
    return cell.startswith("-") and len(cell) > 1 and not (cell[1].isdigit() or cell[1] == ".")
