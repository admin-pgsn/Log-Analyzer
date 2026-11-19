"""Stateless preview/validation of a candidate CDR file (CSV, XLS, XLSX, XML).

The file is written to a temporary file (never to evidence storage, nothing in the
database), content-checked against its format, parsed with the same parser as
processing, and the first rows are mapped, normalized and validated with the same
rules. Duplicate detection is not part of the preview (it needs stored records).
The temporary file is always deleted. `preview_stored_file` previews a preserved
evidence file in place (read-only) so a failed file's mapping can be corrected.
"""

import hashlib
import os
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.cdr.core.config import Settings
from app.cdr.models.cdr_record import CONTRACT_FIELDS
from app.cdr.parsers import get_parser
from app.cdr.parsers.base_parser import ParseError, ParseOptions, is_blank
from app.cdr.security.hashing import CHUNK_SIZE
from app.cdr.services.evidence_service import HEAD_BYTES
from app.cdr.services.mapping_service import (
    MAPPABLE_FIELDS,
    FieldMapping,
    UNITLESS_DURATION_ALIASES,
    _loose_key,
    analyse_columns,
    looks_like_phone_numbers,
    sample_rows,
)
from app.cdr.services.upload_service import IncomingFile, UploadRejected, effective_format
from app.cdr.services.validation_service import RowRules, validate_row
from app.cdr.utils.file_types import detect_media_type, is_xlsx_package

MAX_PREVIEW_ROWS = 200


@dataclass
class PreviewResult:
    file_name: str
    file_format: str
    detected_media_type: str
    size_bytes: int
    sha256: str
    columns: list[str] = field(default_factory=list)
    suggested_mapping: dict[str, str | None] = field(default_factory=dict)
    effective_mapping: dict[str, str | None] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    rows_checked: int = 0
    accepted: int = 0
    rejected: int = 0
    warnings: int = 0
    blank_rows_skipped: int = 0
    truncated: bool = False
    parse_error: dict[str, Any] | None = None
    options: dict[str, Any] = field(default_factory=dict)
    auto_mapped: dict[str, str] = field(default_factory=dict)
    ambiguous_mappings: dict[str, list[str]] = field(default_factory=dict)
    mapping_checks: list[dict[str, Any]] = field(default_factory=list)
    timezone_summary: dict[str, Any] = field(default_factory=dict)




def _issue(e, severity: str) -> dict[str, Any]:
    return {"code": e.code, "severity": severity, "message": e.message, "field_name": e.field_name,
            "source_column": e.source_column, "source_value": e.source_value}


def _write_temp(file: IncomingFile, suffix: str, settings: Settings) -> tuple[Path, int, str, bytes]:
    directory = str(settings.upload_temp_dir) if settings.upload_temp_dir else None
    if directory:
        os.makedirs(directory, exist_ok=True)
    handle = tempfile.NamedTemporaryFile(delete=False, suffix=f".{suffix}", dir=directory)
    digest, size, head = hashlib.sha256(), 0, b""
    try:
        with handle:
            for chunk in iter(lambda: file.stream.read(CHUNK_SIZE), b""):
                size += len(chunk)
                if size > settings.max_upload_size_bytes:
                    raise UploadRejected(413, "FILE_TOO_LARGE",
                                         f"Each file may be at most {settings.max_upload_size_mb} MB.",
                                         file.filename)
                if len(head) < HEAD_BYTES:
                    head += chunk[: HEAD_BYTES - len(head)]
                digest.update(chunk)
                handle.write(chunk)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise
    return Path(handle.name), size, digest.hexdigest(), head


def preview_file(*, file: IncomingFile, case_id: str, settings: Settings, options: ParseOptions,
                 mapping: FieldMapping, rules: RowRules, format_override: str | None,
                 max_rows: int = 20) -> PreviewResult:
    fmt = effective_format(file, settings, format_override)
    path, size, sha256, head = _write_temp(file, fmt, settings)
    try:
        if size == 0:
            raise UploadRejected(422, "EMPTY_FILE", "The file is empty.", file.filename)
        detected = detect_media_type(fmt, head)
        if detected and fmt == "xlsx":
            with path.open("rb") as handle:
                detected = detected if is_xlsx_package(handle) else None
        if detected is None:
            raise UploadRejected(415, "CONTENT_TYPE_MISMATCH",
                                 f"The file content does not match the {fmt.upper()} format.",
                                 file.filename)

        return _preview_parsed(path, file_name=file.filename, fmt=fmt, detected=detected, size=size,
                               sha256=sha256, case_id=case_id, options=options, mapping=mapping,
                               rules=rules, format_override=format_override, max_rows=max_rows)
    finally:
        path.unlink(missing_ok=True)


def _preview_parsed(path: Path, *, file_name: str, fmt: str, detected: str | None, size: int,
                    sha256: str, case_id: str, options: ParseOptions, mapping: FieldMapping,
                    rules: RowRules, format_override: str | None, max_rows: int) -> PreviewResult:
    """Parse and validate the first rows of `path` with the processing rules (read-only)."""
    result = PreviewResult(file_name=file_name, file_format=fmt, detected_media_type=detected,
                           size_bytes=size, sha256=sha256,
                           options={**rules.as_dict(), "encoding": options.encoding,
                                    "csv_delimiter": options.csv_delimiter,
                                    "sheet_name": options.sheet_name,
                                    "asn1_profile": options.asn1_profile,
                                    "header_row": options.header_row,
                                    "format_override": format_override})
    columns: dict[str, None] = {}
    limit = max(1, min(max_rows, MAX_PREVIEW_ROWS))
    # Same auto-mapping as processing: targets not given explicitly are completed with the
    # shared rules over the same sample, so preview and import use the same mapping.
    sample_columns, sample = sample_rows(get_parser(fmt).parse(path, options))
    analysis = analyse_columns(sample_columns, sample)
    mapping, result.auto_mapped = mapping.complete(sample_columns, sample)
    checked_rows = []
    try:
        for row in get_parser(fmt).parse(path, options):
            if is_blank(row.values) and not row.issues:
                result.blank_rows_skipped += 1
                continue
            if result.rows_checked >= limit:
                result.truncated = True
                break
            columns.update(dict.fromkeys(row.values))
            checked = validate_row(row, mapping, case_id, rules)
            checked_rows.append((row, checked))
            result.rows_checked += 1
            result.warnings += len(checked.warnings)
            if checked.accepted:
                result.accepted += 1
            else:
                result.rejected += 1
            result.rows.append({
                "row_number": row.row_number,
                "status": "accepted" if checked.accepted else "rejected",
                "source_values": row.values,
                "normalized": (dict(checked.normalized)
                               if checked.accepted else None),
                "issues": [_issue(e, "error") for e in checked.errors]
                          + [_issue(w, "warning") for w in checked.warnings],
            })
    except ParseError as exc:
        result.parse_error = {"code": exc.code, "message": exc.message, "row_number": exc.row_number}
    except Exception as exc:  # noqa: BLE001  corrupt file inside a parser library
        result.parse_error = {"code": "UNREADABLE_FILE", "message": f"The file could not be read: {exc}",
                              "row_number": None}
    
    result.columns = list(columns)
    result.suggested_mapping = analysis.mapping
    resolved, _ = mapping.resolve(result.columns)
    result.effective_mapping = {f: resolved.get(f) for f in MAPPABLE_FIELDS}
    result.ambiguous_mappings = {t: c for t, c in analysis.ambiguous.items() if t not in resolved}
    duration_column = resolved.get("duration_seconds")
    result.mapping_checks = mapping_checks(
        resolved, checked_rows, rules, result.ambiguous_mappings,
        unitless_duration=bool(duration_column) and _loose_key(duration_column) in UNITLESS_DURATION_ALIASES)
    result.timezone_summary = timezone_summary(checked_rows, rules)
    return result


def preview_stored_file(*, path: Path, file_name: str, file_format: str, detected: str | None,
                        size: int, sha256: str, case_id: str, options: ParseOptions,
                        mapping: FieldMapping, rules: RowRules, format_override: str | None,
                        max_rows: int = 20) -> PreviewResult:
    """Preview an already-preserved evidence file (e.g. to correct the mapping of a failed
    file before retrying). The original is only read: it is never modified or deleted."""
    return _preview_parsed(path, file_name=file_name, fmt=file_format, detected=detected, size=size,
                           sha256=sha256, case_id=case_id, options=options, mapping=mapping,
                           rules=rules, format_override=format_override, max_rows=max_rows)


# --- field-level checks of a mapping (values, not names) -----------------------------------

SAMPLE_VALUES = 3


def _samples(values) -> list[str]:
    seen = list(dict.fromkeys(v for v in values if v))
    return [v if len(v) <= 40 else v[:37] + "..." for v in seen[:SAMPLE_VALUES]]


def mapping_checks(resolved: dict[str, str], checked_rows, rules: RowRules,
                   ambiguous: dict[str, list[str]], unitless_duration: bool = False) -> list[dict[str, Any]]:
    """Per mapped field: are the sampled source values valid for the target type?

    error   MAPPING_TYPE_MISMATCH: every non-empty sampled value fails the target's rule
            (e.g. a phone column mapped to timestamp). Blocks the import in the UI.
    warning SOME_VALUES_INVALID: some values fail; only those rows will be rejected.
    warning NOT_PHONE_LIKE, EMPTY_COLUMN, FIELD_WARNINGS, DURATION_UNIT_UNSTATED,
            AMBIGUOUS_MAPPING (several columns qualify, none chosen).
    error   REQUIRED_FIELD_NOT_MAPPED (REQUIRED_CDR_FIELDS)."""
    checks: list[dict[str, Any]] = []

    def add(level, code, target, column, message, samples=()):
        checks.append({"level": level, "code": code, "field": target, "column": column,
                       "message": message, "samples": list(samples)})

    for target, column in resolved.items():
        if target in ("case_id", "import_id", "source_file"):
            continue
        values = [(row.values.get(column) or "").strip() for row, _ in checked_rows]
        non_empty = [v for v in values if v]
        if checked_rows and not non_empty:
            add("warning", "EMPTY_COLUMN", target, column,
                f"Column '{column}' is empty in the sampled rows.")
            continue
        bad = [(row.values.get(column) or "").strip() for row, res in checked_rows
               if any(e.field_name == target for e in res.errors)]
        reasons = list(dict.fromkeys(e.message for _, res in checked_rows for e in res.errors
                                     if e.field_name == target))
        if non_empty and len(bad) >= len(non_empty):
            add("error", "MAPPING_TYPE_MISMATCH", target, column,
                f"None of the {len(non_empty)} sampled values in '{column}' are valid for {target}. "
                f"{reasons[0] if reasons else ''}".strip(), _samples(bad))
        elif bad:
            add("warning", "SOME_VALUES_INVALID", target, column,
                f"{len(bad)} of {len(non_empty)} sampled values in '{column}' are invalid for {target}; "
                "only those rows will be rejected.", _samples(bad))
        if target in ("a_party", "b_party") and non_empty and not looks_like_phone_numbers(non_empty):
            add("warning", "NOT_PHONE_LIKE", target, column,
                f"Values in '{column}' do not look like phone numbers; check the mapping.",
                _samples(non_empty))
        codes = sorted({w.code for _, res in checked_rows for w in res.warnings if w.field_name == target})
        if codes:
            add("warning", "FIELD_WARNINGS", target, column,
                f"Values in '{column}' raise warnings: {', '.join(codes)} (stored as given).")
    if unitless_duration and "duration_seconds" in resolved:
        add("warning", "DURATION_UNIT_UNSTATED", "duration_seconds", resolved["duration_seconds"],
            f"'{resolved['duration_seconds']}' does not state a unit; confirm the values are seconds.")
    for target, candidates in ambiguous.items():
        add("warning", "AMBIGUOUS_MAPPING", target, None,
            f"Several columns could be {target}: {', '.join(candidates)}. Choose one manually.")
    for target in rules.required_fields:
        if target not in resolved:
            add("error", "REQUIRED_FIELD_NOT_MAPPED", target, None,
                f"{target} is required by the CDR contract but not mapped.")
    return checks


def timezone_summary(checked_rows, rules: RowRules) -> dict[str, Any]:
    """How the sampled timestamps get their UTC value (never guessed)."""
    # utc_not_derived > 0 means processing will FAIL (SOURCE_TIMEZONE_REQUIRED) until a
    # source timezone is selected AND confirmed (OPEN-06); an unconfirmed zone is not applied.
    summary = {"source_timezone": rules.source_timezone,
               "source_timezone_confirmed": rules.source_timezone_confirmed,
               "rows_with_timestamp": 0,
               "from_source_offset": 0, "converted_with_timezone": 0, "utc_not_derived": 0,
               "ambiguous_local_time": 0, "nonexistent_local_time": 0, "example": None}
    for _, res in checked_rows:
        codes = {w.code for w in res.warnings}
        local = res.normalized.get("timestamp")
        if local is None:
            continue
        summary["rows_with_timestamp"] += 1
        source = res.normalized.get("timestamp_tz_source")
        if source == "source_offset":
            summary["from_source_offset"] += 1
        elif source == "import_timezone":
            summary["converted_with_timezone"] += 1
        elif "TIMESTAMP_AMBIGUOUS_LOCAL_TIME" in codes:
            summary["ambiguous_local_time"] += 1
        elif "TIMESTAMP_NONEXISTENT_LOCAL_TIME" in codes:
            summary["nonexistent_local_time"] += 1
        else:
            summary["utc_not_derived"] += 1
        utc = res.normalized.get("timestamp_utc")
        if summary["example"] is None and utc is not None:
            summary["example"] = {"local": local.isoformat(), "utc": utc.isoformat().replace("+00:00", "Z"),
                                  "source": source}
    return summary
