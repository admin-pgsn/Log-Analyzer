"""Upload policy (D3-DESIGN; human-readable version: docs/UPLOAD_SECURITY_POLICY.md).

Accepted types are the formats Developer 3 itself imports (D3-01 tower master data):
CSV (UTF-8) and XLSX. Everything else is refused. Client-declared MIME types are only
checked against an allow-list (never trusted); the decision is made from the actual bytes.
"""

from __future__ import annotations

from dataclasses import dataclass

from app.cdr.core.location_config import Settings

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
CSV_MEDIA_TYPE = "text/csv"

# Declared types browsers/tools commonly send for each format. Anything else is refused.
_GENERIC = frozenset({"application/octet-stream"})
CSV_DECLARED = _GENERIC | {
    "text/csv",
    "text/plain",
    "application/csv",
    "application/vnd.ms-excel",
    "text/comma-separated-values",
}
XLSX_DECLARED = _GENERIC | {XLSX_MEDIA_TYPE, "application/zip"}


@dataclass(frozen=True)
class FileTypeRule:
    extension: str
    kind: str  # "csv" | "xlsx"
    max_bytes: int
    detected_media_type: str
    allowed_declared_media_types: frozenset[str]


@dataclass(frozen=True)
class UploadPolicy:
    rules: dict[str, FileTypeRule]
    scan_timeout_seconds: float
    csv_max_line_bytes: int = 65_536
    csv_max_columns: int = 512
    xlsx_max_entries: int = 10_000
    xlsx_max_uncompressed_bytes: int = 200 * 1024 * 1024
    xlsx_max_compression_ratio: int = 100
    xlsx_ratio_min_entry_bytes: int = 1024 * 1024

    def rule_for(self, extension: str) -> FileTypeRule | None:
        return self.rules.get(extension.lower())


def normalize_media_type(value: str | None) -> str | None:
    if value is None:
        return None
    base = value.split(";", 1)[0].strip().lower()
    return base or None


def policy_from_settings(settings: Settings) -> UploadPolicy:
    return UploadPolicy(
        rules={
            "csv": FileTypeRule(
                "csv", "csv", settings.upload_csv_max_bytes, CSV_MEDIA_TYPE, frozenset(CSV_DECLARED)
            ),
            "xlsx": FileTypeRule(
                "xlsx",
                "xlsx",
                settings.upload_xlsx_max_bytes,
                XLSX_MEDIA_TYPE,
                frozenset(XLSX_DECLARED),
            ),
        },
        scan_timeout_seconds=settings.scanner_timeout_seconds,
    )
