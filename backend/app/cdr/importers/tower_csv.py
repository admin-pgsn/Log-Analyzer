"""D3-01: validate a tower list (CSV) against the declared identifier format.

Pure parsing and validation: this module does not store the file, write to the database or
release anything. The import service (``app.cdr.services.tower_import``) calls it for
validate-only, release and resume, always with the parameters stored on the batch.

Row errors carry row number, field, code and a fixed message - never the cell value.
Column names are PROPOSED (contract C-02 with Developer 1). An optional per-upload column
mapping (D3-01 Step D) renames source headers to these standard names.
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from app.cdr.domain.country_profile import PINCODE_PATTERN, TowerProfile, get_profile
from app.cdr.domain.tower_key import TowerKey, TowerKeyError, normalise

MAX_BYTES = 20 * 1024 * 1024
MAX_ROWS = 100_000
REQUIRED_COLUMNS = ("generation", "mcc", "mnc", "area_code", "cell_identity")
OPTIONAL_COLUMNS = (
    "cell_id_kind",
    "latitude",
    "longitude",
    "azimuth_deg",
    "site_name",
    "address",
    "district",
    "province",
    "cell_attribution",
)
# India profile (Phase 2D): ``state`` is stored in the ``province`` column. Kept apart so the
# C-02 standard column set stays exactly as agreed; these names may also be column-mapped.
INDIA_COLUMNS = ("state", "telecom_circle", "pincode")
ATTRIBUTIONS = ("a_party", "b_party", "unknown")
STANDARD_COLUMNS = (*REQUIRED_COLUMNS, *OPTIONAL_COLUMNS)
MAPPABLE_COLUMNS = (*STANDARD_COLUMNS, *INDIA_COLUMNS)
MAX_MAPPED_HEADER = 64  # characters of one source header in a column mapping (Step D)
# PROPOSED Nepal bounding box (decision D-14 open): rows outside get a warning, not an error.
# Kept for backward compatibility; the active box comes from ``app.cdr.domain.country_profile``.
NEPAL_BBOX = (26.3, 30.5, 80.0, 88.3)  # lat_min, lat_max, lon_min, lon_max
MAX_ADMIN_TEXT = 64  # district / state / telecom circle (column width)

MESSAGES = {
    "missing": "Required value is missing.",
    "invalid_digits": "Value is not a valid number in the declared format.",
    "invalid_length": "Value has an invalid number of digits.",
    "out_of_range": "Value is outside the range allowed for this generation.",
    "reserved_value": "Value is reserved and cannot identify a cell.",
    "unknown_generation": "Generation must be 2G, 3G, 4G or 5G.",
    "not_allowed_for_generation": "Cell identity kind is not allowed for this generation.",
    "unknown_base": "Declared number format is unknown.",
    "invalid_coordinate": "Coordinate is not a valid number in range.",
    "coordinates_incomplete": "Latitude and longitude must both be present or both be empty.",
    "outside_nepal_bbox": "Coordinates lie outside the PROPOSED Nepal bounding box.",
    "outside_india_bbox": "Coordinates lie outside the PROPOSED India bounding box.",
    "mcc_not_allowed": "MCC is not valid for the selected country profile.",
    "invalid_pincode": "PIN code must be 6 digits and must not start with 0.",
    "invalid_admin_text": "Value is empty, too long or contains non-printable characters.",
    "missing_coordinates": "No coordinates; the tower cannot be placed on a map.",
    "invalid_azimuth": "Azimuth must be a whole number from 0 to 359.",
    "invalid_attribution": "Cell attribution must be a_party, b_party or unknown.",
    "duplicate_in_file": "The same logical tower appears more than once in this file.",
}


class TowerFileError(ValueError):
    """The whole file is unusable (encoding, header, size). Carries no content."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class RowIssue:
    row_number: int
    field: str
    code: str
    severity: str  # "error" or "warning"
    message: str


@dataclass(frozen=True)
class TowerRecord:
    row_number: int
    key: TowerKey
    latitude: float | None
    longitude: float | None
    coordinates_status: str
    azimuth_deg: int | None
    attributes: dict[str, str]
    raw_identifier: dict[str, str]
    cell_attribution: str = "unknown"


@dataclass
class ValidationReport:
    effective_from: str
    total_rows: int = 0
    accepted: int = 0
    rejected: int = 0
    warnings: int = 0
    by_generation: dict[str, int] = field(default_factory=dict)
    issues: list[RowIssue] = field(default_factory=list)
    records: list[TowerRecord] = field(default_factory=list)

    def summary(self) -> dict:
        return {
            "mode": "validate_only",
            "effective_from": self.effective_from,
            "total_rows": self.total_rows,
            "accepted": self.accepted,
            "rejected": self.rejected,
            "warnings": self.warnings,
            "by_generation": self.by_generation,
            "issues": [asdict(i) for i in self.issues],
        }


def _header_name(text: str) -> str:
    return text.strip().lower()


def normalise_column_map(raw: object) -> dict[str, str] | None:
    """Validate a per-upload column mapping ``{standard column: source header}`` (Step D).

    Returns the canonical NON-IDENTITY part (source headers trimmed and lower-cased, keys
    sorted) or ``None`` when nothing is renamed. Fixed codes only - header text is never part
    of an error: ``invalid_column_map`` (not an object, unknown key, value not a string of
    1-64 printable characters), ``column_map_conflict`` (two standard columns mapped to the
    same source header, identity pairs included).
    """
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise TowerFileError("invalid_column_map")
    pairs: list[tuple[str, str]] = []
    for key, value in raw.items():
        if not isinstance(key, str) or key not in MAPPABLE_COLUMNS:
            raise TowerFileError("invalid_column_map")
        if (
            not isinstance(value, str)
            or not 1 <= len(value) <= MAX_MAPPED_HEADER
            or not value.isprintable()
            or not value.strip()
        ):
            raise TowerFileError("invalid_column_map")
        pairs.append((key, _header_name(value)))
    sources = [source for _key, source in pairs]
    if len(set(sources)) != len(sources):
        raise TowerFileError("column_map_conflict")
    renamed = {key: source for key, source in pairs if key != source}
    return dict(sorted(renamed.items())) or None


def _apply_column_map(header: list[str], column_map: dict[str, str] | None) -> list[str]:
    """Rename mapped source headers to standard names; refuse missing or colliding columns."""
    mapping = normalise_column_map(column_map)  # stored mappings are re-checked, fail closed
    if mapping is None:
        return header
    by_source = {source: standard for standard, source in mapping.items()}
    if any(source not in header for source in by_source):
        raise TowerFileError("missing_required_column")
    renamed = [by_source.get(name, name) for name in header]
    if len(set(renamed)) != len(renamed):  # a mapped header collides with an unmapped one
        raise TowerFileError("column_map_conflict")
    return renamed


def _issue(row: int, fld: str, code: str, severity: str = "error") -> RowIssue:
    return RowIssue(row, fld, code, severity, MESSAGES[code])


def _coordinate(text: str, low: float, high: float) -> float:
    value = float(text)  # ValueError handled by caller
    if not (low <= value <= high):
        raise ValueError
    return round(value, 6)


def validate_tower_csv(
    content: bytes,
    *,
    effective_from: datetime,
    area_code_base: str = "dec",
    cell_identity_base: str = "dec",
    gnb_id_bits: int | None = None,
    column_map: dict[str, str] | None = None,
    profile: TowerProfile | None = None,
) -> ValidationReport:
    """Validate a tower CSV. ``effective_from`` must carry an explicit UTC offset.

    ``profile`` (Phase 2D) selects the country checks; ``None`` reads ``D3_TOWER_PROFILE``
    (code default ``nepal`` = behaviour unchanged). Under ``india``: MCC must be 404/405, the
    coordinate box is the India box, and ``state`` / ``telecom_circle`` / ``pincode`` are read.

    ``column_map`` (Step D) renames source headers to the standard names before any other
    check; row errors and records always use the standard names.
    """
    if effective_from.tzinfo is None or effective_from.utcoffset() is None:
        raise TowerFileError("effective_from_without_offset")
    if len(content) > MAX_BYTES:
        raise TowerFileError("file_too_large")
    try:
        text = content.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise TowerFileError("not_utf8") from None

    reader = csv.DictReader(io.StringIO(text, newline=""))
    header = [h.strip().lower() for h in (reader.fieldnames or [])]
    if not header:
        raise TowerFileError("empty_file")
    if len(set(header)) != len(header):
        raise TowerFileError("duplicate_column")
    header = _apply_column_map(header, column_map)
    missing = [c for c in REQUIRED_COLUMNS if c not in header]
    if missing:
        raise TowerFileError("missing_required_column")
    reader.fieldnames = header

    prof = profile or get_profile()
    india = prof.code == "india"
    report = ValidationReport(effective_from=effective_from.isoformat())
    seen: dict[str, int] = {}
    generations: Counter[str] = Counter()

    for index, raw in enumerate(reader, start=2):  # row 1 is the header
        if report.total_rows >= MAX_ROWS:
            raise TowerFileError("too_many_rows")
        row = {k: (v or "").strip() for k, v in raw.items() if k is not None}
        if not any(row.values()):
            continue  # blank line
        report.total_rows += 1
        errors: list[RowIssue] = []
        warnings: list[RowIssue] = []

        key: TowerKey | None = None
        try:
            key = normalise(
                row.get("generation"),
                row.get("mcc"),
                row.get("mnc"),
                row.get("area_code"),
                row.get("cell_identity"),
                cell_id_kind=row.get("cell_id_kind") or None,
                area_code_base=area_code_base,  # type: ignore[arg-type]
                cell_identity_base=cell_identity_base,  # type: ignore[arg-type]
                gnb_id_bits=gnb_id_bits,
            )
        except TowerKeyError as exc:
            errors.append(_issue(index, exc.field, exc.code))
        if india and key is not None and not prof.mcc_allowed(key.mcc):
            errors.append(_issue(index, "mcc", "mcc_not_allowed"))

        lat_s, lon_s = row.get("latitude", ""), row.get("longitude", "")
        lat = lon = None
        if bool(lat_s) != bool(lon_s):
            errors.append(
                _issue(index, "latitude" if not lat_s else "longitude", "coordinates_incomplete")
            )
        elif lat_s:
            try:
                lat = _coordinate(lat_s, -90.0, 90.0)
            except ValueError:
                errors.append(_issue(index, "latitude", "invalid_coordinate"))
            try:
                lon = _coordinate(lon_s, -180.0, 180.0)
            except ValueError:
                errors.append(_issue(index, "longitude", "invalid_coordinate"))
        if lat is not None and lon is not None:
            if not prof.in_bbox(lat, lon):
                warnings.append(_issue(index, "latitude", prof.bbox_warning_code, "warning"))
        elif not lat_s and not lon_s:
            warnings.append(_issue(index, "latitude", "missing_coordinates", "warning"))

        azimuth = None
        if row.get("azimuth_deg"):
            text_az = row["azimuth_deg"]
            if text_az.isascii() and text_az.isdigit() and int(text_az) <= 359:
                azimuth = int(text_az)
            else:
                errors.append(_issue(index, "azimuth_deg", "invalid_azimuth"))

        extra: dict[str, str] = {}
        if india:
            for column in ("state", "telecom_circle"):
                value = row.get(column, "")
                if value and not (len(value) <= MAX_ADMIN_TEXT and value.isprintable()):
                    errors.append(_issue(index, column, "invalid_admin_text"))
            for column in ("district", "province"):
                if len(row.get(column, "")) > MAX_ADMIN_TEXT:
                    errors.append(_issue(index, column, "invalid_admin_text"))
            pin = row.get("pincode", "")
            if pin and not (pin.isascii() and PINCODE_PATTERN.fullmatch(pin)):
                errors.append(_issue(index, "pincode", "invalid_pincode"))
            elif pin:
                extra["pincode"] = pin
            if row.get("telecom_circle") and "telecom_circle" not in {i.field for i in errors}:
                extra["telecom_circle"] = row["telecom_circle"]
            if row.get("state") and not row.get("province") and "state" not in {
                i.field for i in errors
            }:
                extra["province"] = row["state"]  # state is stored in the province column

        attribution = (row.get("cell_attribution") or "unknown").lower()
        if attribution not in ATTRIBUTIONS:
            errors.append(_issue(index, "cell_attribution", "invalid_attribution"))
            attribution = "unknown"

        if key is not None and key.logical_key in seen:
            errors.append(_issue(index, "cell_identity", "duplicate_in_file"))

        report.issues.extend(errors + warnings)
        report.warnings += len(warnings)
        if errors or key is None:
            report.rejected += 1
            continue
        seen[key.logical_key] = index
        generations[key.generation] += 1
        report.accepted += 1
        report.records.append(
            TowerRecord(
                row_number=index,
                key=key,
                latitude=lat,
                longitude=lon,
                coordinates_status="present" if lat is not None else "missing",
                azimuth_deg=azimuth,
                attributes={
                    c: row[c]
                    for c in ("site_name", "address", "district", "province")
                    if row.get(c)
                }
                | extra,
                raw_identifier={
                    c: row.get(c, "") for c in (*REQUIRED_COLUMNS, "cell_id_kind") if c in row
                },
                cell_attribution=attribution,
            )
        )

    report.by_generation = dict(sorted(generations.items()))
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.cdr.importers.tower_csv",
        description="D3-01 tower list validation (VALIDATE-ONLY: nothing is stored).",
    )
    parser.add_argument("file", type=Path)
    parser.add_argument(
        "--effective-from",
        required=True,
        help="ISO 8601 with offset, e.g. 2026-11-01T00:00:00+05:45",
    )
    parser.add_argument("--area-code-base", choices=("dec", "hex"), default="dec")
    parser.add_argument("--cell-identity-base", choices=("dec", "hex"), default="dec")
    parser.add_argument("--gnb-id-bits", type=int, default=None)
    parser.add_argument(
        "--profile", choices=("india", "nepal"), default=None, help="default: D3_TOWER_PROFILE"
    )
    parser.add_argument(
        "--show-records", action="store_true", help="also print normalised tower records"
    )
    args = parser.parse_args(argv)

    try:
        effective = datetime.fromisoformat(args.effective_from)
        report = validate_tower_csv(
            args.file.read_bytes(),
            effective_from=effective,
            area_code_base=args.area_code_base,
            cell_identity_base=args.cell_identity_base,
            gnb_id_bits=args.gnb_id_bits,
            profile=get_profile(args.profile),
        )
    except TowerFileError as exc:
        print(json.dumps({"mode": "validate_only", "file_error": exc.code}))
        return 2
    except ValueError:
        print(json.dumps({"mode": "validate_only", "file_error": "invalid_effective_from"}))
        return 2

    out = report.summary()
    if args.show_records:
        out["records"] = [
            {
                "row_number": r.row_number,
                "logical_key": r.key.logical_key,
                "generation": r.key.generation,
                "area_code": r.key.area_code,
                "site_id": r.key.site_id,
                "local_cell_id": r.key.local_cell_id,
                "latitude": r.latitude,
                "longitude": r.longitude,
                "coordinates_status": r.coordinates_status,
                "azimuth_deg": r.azimuth_deg,
                **r.attributes,
            }
            for r in report.records
        ]
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0 if report.rejected == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
