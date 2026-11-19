"""Case workbook (.xlsx) → every evidence table in one custody batch (owner request 2026-11-11; docs/DATA_FORMATS.md §9).

One Excel workbook carries a whole case data set. Each **evidence sheet** maps to one table; the sheets are read in
a fixed order and every data row is one *source record* (``received == parsed + rejected``):

=================  ======================  =====================================================================
sheet              table                   one row is
=================  ======================  =====================================================================
Subscribers        subscriber_profile      subscriber details from the operator's customer records
Cell_Sites         cell_site               a serving cell: ID, site name, latitude/longitude, azimuth, coverage
AAA_Sessions       aaa_session             a RADIUS accounting session (who held which private IP, when)
CGNAT              nat_translation         a CGNAT port-block allocation (private IP → public IP + port range)
IPDR_Sessions      ipdr_flow               an IP session: times, IPs, ports, bytes, serving cell, domain
CDR                cdr_record              a call or SMS
Device_Artefacts   device_artefact         a record recovered from a seized handset (not operator data)
=================  ======================  =====================================================================

**Reference sheets** (``GeoIP_City``, ``GeoIP_ASN``, ``Threat_Intel``) are not evidence rows: they are loaded as
versioned GeoIP datasets and a threat-intel feed snapshot by :mod:`app.ingest.workbook` before the batch is
processed, and ignored here. ``Case`` names the case and the operator; ``Control_Totals`` lists the expected number
of data rows per sheet and is **checked**: a workbook whose sheets do not match its own totals is refused as
incomplete. Other sheets (``Read_Me``) are ignored.

Values: the first row of a sheet is its header; header names are matched case-insensitively and ignoring spaces,
hyphens and a trailing ``(IST)``, with the aliases in :data:`SHEETS`. Times are local times in the operator's time
zone (IST for Indian operators) given as Excel date-times, Excel serial numbers or text ``DD-MM-YYYY HH:MM:SS`` /
``YYYY-MM-DD HH:MM:SS``; a value with an explicit UTC offset is taken as given. Numbers are normalised exactly as
the CSV parsers do (``app.ingest.normalize``): ``9876543210`` → ``919876543210``. A row that fails a rule is
rejected with its reason and an excerpt; the rest of the workbook is still loaded.

Safety: before openpyxl reads anything the archive is checked (:func:`check_archive`): size and compression-ratio
limits, no macro project (``vbaProject.bin``), no external links, and no DTD or entity declaration in any XML part.
Formulas are never evaluated: the cached value is read, and a formula without one is an empty cell.
"""
from __future__ import annotations

import re
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, timedelta, timezone
from typing import BinaryIO

from app.ipdr.ingest import normalize as norm
from app.ipdr.ingest.base import Item, ParseContext, ParseError, ParseStats, Reject, Row

UTC = timezone.utc
MAX_UNCOMPRESSED = 400 * 1024 * 1024      # all XML parts together
MAX_RATIO = 150                           # uncompressed / compressed, per part (zip-bomb guard)
_DTD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
EXCEL_EPOCH = datetime(1899, 12, 30)


class WorkbookError(ParseError):
    """The workbook as a whole is refused (unsafe archive, missing sheet or column, totals do not match)."""


# --------------------------------------------------------------------------- format
# sheet → (table, {canonical column: aliases}, required columns)
SHEETS: dict[str, tuple[str, dict[str, tuple[str, ...]], tuple[str, ...]]] = {
    "Subscribers": ("subscriber_profile", {
        "msisdn": ("mobile_number", "number", "mobile"), "imsi": (), "imei": (),
        "full_name": ("name", "customer_name", "subscriber_name"), "address": ("customer_address",),
        "city": (), "state": (), "pincode": ("pin", "pin_code"), "email": (),
        "alt_msisdn": ("alternate_number", "alt_number"), "id_document": ("id_proof", "kyc_document"),
        "connection_type": ("plan_type",), "activation_date": ("activation",), "device_model": ("handset", "imei_model"),
    }, ("full_name",)),
    "Cell_Sites": ("cell_site", {
        "cell_id": ("cell", "ecgi"), "site_id": ("tower_id",), "site_name": ("tower_name", "site"),
        "latitude": ("lat", "tower_latitude"), "longitude": ("lon", "lng", "tower_longitude"),
        "azimuth": ("tower_azimuth",), "coverage_m": ("coverage", "radius_m"), "city": (), "state": ("circle",),
        "address": ("location", "tower_location"), "rat": ("technology", "network_type"),
    }, ("cell_id", "site_name", "latitude", "longitude")),
    "AAA_Sessions": ("aaa_session", {
        "session_id": ("acct_session_id",), "msisdn": ("number",), "imsi": (), "imei": (),
        "framed_ip": ("private_ip", "subscriber_ip", "source_ip"), "nas_ip": (),
        "start_time": ("acct_start", "session_start"), "stop_time": ("acct_stop", "session_end", "end_time"),
        "rat": ("rat_type",), "cell_id": (), "realm": (),
    }, ("session_id", "framed_ip", "start_time")),
    "CGNAT": ("nat_translation", {
        "private_ip": ("source_ip", "subscriber_ip"), "public_ip": ("nat_ip",), "port_start": ("block_start",),
        "port_end": ("block_end",), "alloc_start": ("start_time", "allocated_at"),
        "alloc_end": ("end_time", "released_at"), "protocol": (), "nat_device": ("device",),
    }, ("private_ip", "public_ip", "port_start", "port_end", "alloc_start")),
    "IPDR_Sessions": ("ipdr_flow", {
        "record_id": ("id",), "start_time": ("session_start",), "end_time": ("session_end",),
        "msisdn": ("number",), "imsi": (), "imei": (),
        "subscriber_ip": ("source_ip", "private_ip"), "subscriber_port": ("source_port",),
        "public_ip": ("nat_ip", "public_source_ip"), "public_port": ("nat_port", "public_ip_port"),
        "dst_ip": ("destination_ip",), "dst_port": ("destination_port",), "protocol": ("destination_protocol",),
        "bytes_up": ("upload_volume", "uplink_bytes"), "bytes_down": ("download_volume", "downlink_bytes"),
        "packets_up": (), "packets_down": (), "domain": ("host", "sni"), "domain_source": (),
        "apn": (), "rat": ("rat_type", "network_type"), "cell_id": (), "session_type": (),
    }, ("record_id", "start_time", "end_time", "subscriber_ip", "dst_ip", "protocol", "bytes_up", "bytes_down")),
    "CDR": ("cdr_record", {
        "record_id": ("id",), "call_type": ("record_type", "type"), "direction": (),
        "a_number": ("a_party", "calling_number", "msisdn"), "b_number": ("b_party", "called_number"),
        "imsi": (), "imei": (), "start_time": ("call_start",), "duration_s": ("duration", "call_duration_s"),
        "cell_id": (), "lac": ("tac",),
    }, ("record_id", "call_type", "a_number", "start_time", "duration_s")),
    "Device_Artefacts": ("device_artefact", {
        "observed_at": ("time", "visited_at"), "msisdn": (), "imsi": (), "imei": (),
        "artefact_type": ("type",), "url": (), "host": ("domain",), "title": ("page_title",),
        "source": ("evidence_source",), "note": ("remarks",),
    }, ("observed_at", "artefact_type", "source")),
}
REFERENCE_SHEETS = ("GeoIP_City", "GeoIP_ASN", "Threat_Intel")
CONTROL_SHEET = "Control_Totals"
CASE_SHEET = "Case"
DOMAIN_SOURCES = ("sni", "dns", "observed", "inferred")
CALL_TYPES = {"voice": "voice", "call": "voice", "sms": "sms", "data": "data"}


def header_key(raw) -> str:
    s = str(raw or "").strip().lower()
    s = re.sub(r"\(\s*(ist|utc|local)\s*\)$", "", s).strip()
    return re.sub(r"[\s\-/]+", "_", s).strip("_")


def _columns(header: list, spec: dict[str, tuple[str, ...]]) -> dict[str, int]:
    """Canonical column → index in the sheet, from the header row and the aliases."""
    keys = [header_key(h) for h in header]
    out: dict[str, int] = {}
    for col, aliases in spec.items():
        for name in (col, *aliases):
            if name in keys:
                out[col] = keys.index(name)
                break
    return out


# --------------------------------------------------------------------------- archive safety
def check_archive(fh: BinaryIO) -> None:
    """Refuse unsafe or unsupported workbooks before any XML is parsed."""
    try:
        zf = zipfile.ZipFile(fh)
    except zipfile.BadZipFile:
        raise WorkbookError("not an .xlsx workbook (the file is not a ZIP archive; .xls and .csv are not workbooks)")
    total = 0
    with zf:
        names = zf.namelist()
        if "xl/workbook.xml" not in names:
            raise WorkbookError("not an .xlsx workbook (xl/workbook.xml missing)")
        if any(n.lower().endswith("vbaproject.bin") for n in names):
            raise WorkbookError("macro-enabled workbooks are refused (vbaProject.bin present)")
        if any(n.lower().startswith("xl/externallinks/") for n in names):
            raise WorkbookError("workbooks with external links are refused")
        for info in zf.infolist():
            total += info.file_size
            if total > MAX_UNCOMPRESSED:
                raise WorkbookError(f"workbook content larger than {MAX_UNCOMPRESSED // 2**20} MB uncompressed")
            if info.compress_size and info.file_size / info.compress_size > MAX_RATIO and info.file_size > 2**20:
                raise WorkbookError(f"part {info.filename} is compressed suspiciously well (zip-bomb guard)")
            if info.filename.endswith((".xml", ".rels", ".vml")):
                with zf.open(info) as part:
                    tail = b""
                    while chunk := part.read(1 << 20):
                        if _DTD.search(tail + chunk):
                            raise WorkbookError(f"part {info.filename} contains a DTD or entity declaration (refused)")
                        tail = chunk[-16:]
    fh.seek(0)


# --------------------------------------------------------------------------- cell values
def text_of(v) -> str:
    """Cell value → text. Whole floats lose their '.0' (numbers typed into Excel)."""
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, datetime):
        return v.isoformat(sep=" ")
    return str(v).strip()


_TIME_FORMATS = ("%d-%m-%Y %H:%M:%S", "%d-%m-%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M:%S")


def time_of(v, tz, field: str) -> datetime:
    """Local time in the operator's zone (Excel date-time, serial number or text) → aware UTC."""
    if isinstance(v, datetime):
        dt = v
    elif isinstance(v, date):
        dt = datetime(v.year, v.month, v.day)
    elif isinstance(v, (int, float)) and not isinstance(v, bool):
        if not 20000 <= v <= 80000:
            raise norm.NormalizationError("invalid_timestamp", f"{field}: serial {v!r} out of range")
        dt = EXCEL_EPOCH + timedelta(days=float(v))
        dt = dt.replace(microsecond=0) if dt.microsecond < 500_000 else (dt + timedelta(seconds=1)).replace(microsecond=0)
    else:
        s = text_of(v)
        if not s:
            raise norm.NormalizationError("invalid_timestamp", f"{field}: empty")
        dt = None
        for fmt in _TIME_FORMATS:
            try:
                dt = datetime.strptime(s, fmt)
                break
            except ValueError:
                continue
        if dt is None:
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                raise norm.NormalizationError("invalid_timestamp", f"{field}: {s!r}") from None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=tz)
    return dt.astimezone(UTC)


def date_of(v, field: str) -> date | None:
    if v in (None, ""):
        return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    s = text_of(v)
    for fmt in ("%d-%m-%Y", "%Y-%m-%d", "%d/%m/%Y"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    raise norm.NormalizationError("invalid_date", f"{field}: {s!r}")


def _opt(r: dict, k: str) -> str:
    return text_of(r.get(k))


def _limit(s: str, n: int, field: str) -> str | None:
    if not s:
        return None
    if len(s) > n:
        raise norm.NormalizationError("value_too_long", f"{field}: longer than {n} characters")
    return s


def _ident(r: dict, ctx: ParseContext, msisdn_key: str = "msisdn") -> tuple[str | None, str | None, str | None]:
    m = _opt(r, msisdn_key)
    return (norm.msisdn_e164(m, ctx.country_code) if m else None,
            norm.imsi(_opt(r, "imsi")) if _opt(r, "imsi") else None,
            norm.imei(_opt(r, "imei")) if _opt(r, "imei") else None)


def _float(r: dict, k: str, lo: float, hi: float) -> float:
    try:
        x = float(text_of(r.get(k)))
    except ValueError:
        raise norm.NormalizationError("invalid_number", f"{k}: {r.get(k)!r}") from None
    if not lo <= x <= hi:
        raise norm.NormalizationError("out_of_range", f"{k}: {x} not in {lo}..{hi}")
    return x


def _int_opt(r: dict, k: str, lo: int, hi: int) -> int | None:
    s = _opt(r, k)
    if not s:
        return None
    if not s.isdigit() or not lo <= int(s) <= hi:
        raise norm.NormalizationError("out_of_range", f"{k}: {s!r} not in {lo}..{hi}")
    return int(s)


# --------------------------------------------------------------------------- one row per table
def _subscriber(r, ctx, ref):
    msisdn, imsi, imei = _ident(r, ctx)
    if not (msisdn or imsi):
        raise norm.NormalizationError("missing_identity", "MSISDN or IMSI required")
    alt = _opt(r, "alt_msisdn")
    return {"operator_id": ctx.operator_id, "msisdn": msisdn, "imsi": imsi, "imei": imei,
            "full_name": _limit(_opt(r, "full_name"), 200, "full_name"),
            "address": _limit(_opt(r, "address"), 500, "address"), "city": _limit(_opt(r, "city"), 100, "city"),
            "state": _limit(_opt(r, "state"), 100, "state"), "pincode": _limit(_opt(r, "pincode"), 10, "pincode"),
            "email": _limit(_opt(r, "email"), 254, "email"),
            "alt_msisdn": norm.msisdn_e164(alt, ctx.country_code) if alt else None,
            "id_document": _limit(_opt(r, "id_document"), 120, "id_document"),
            "connection_type": _limit(_opt(r, "connection_type").lower(), 16, "connection_type"),
            "activation_date": date_of(r.get("activation_date"), "activation_date"),
            "device_model": _limit(_opt(r, "device_model"), 100, "device_model"), "source_record_ref": ref}


def _cell(r, ctx, ref):
    return {"operator_id": ctx.operator_id, "cell_id": _limit(_opt(r, "cell_id"), 32, "cell_id"),
            "site_id": _limit(_opt(r, "site_id"), 64, "site_id"),
            "site_name": _limit(_opt(r, "site_name"), 200, "site_name"),
            "latitude": _float(r, "latitude", -90, 90), "longitude": _float(r, "longitude", -180, 180),
            "azimuth": _int_opt(r, "azimuth", 0, 359), "coverage_m": _int_opt(r, "coverage_m", 1, 100000),
            "city": _limit(_opt(r, "city"), 100, "city"), "state": _limit(_opt(r, "state"), 100, "state"),
            "address": _limit(_opt(r, "address"), 300, "address"), "rat": _limit(_opt(r, "rat"), 16, "rat"),
            "source_record_ref": ref}


def _aaa(r, ctx, ref):
    msisdn, imsi, imei = _ident(r, ctx)
    if not (msisdn or imsi):
        raise norm.NormalizationError("missing_identity", "MSISDN or IMSI required")
    start = time_of(r.get("start_time"), ctx.timezone, "start_time")
    stop = time_of(r.get("stop_time"), ctx.timezone, "stop_time") if _opt(r, "stop_time") else None
    if stop is not None and stop < start:
        raise norm.NormalizationError("end_before_start", "stop_time before start_time")
    return {"operator_id": ctx.operator_id, "realm": _limit(_opt(r, "realm"), 100, "realm"),
            "framed_ip": norm.ip(_opt(r, "framed_ip"), "framed_ip"), "msisdn": msisdn, "imsi": imsi, "imei": imei,
            "imeisv": None, "session_id": _limit(_opt(r, "session_id"), 128, "session_id"),
            "nas_ip": norm.ip(_opt(r, "nas_ip"), "nas_ip") if _opt(r, "nas_ip") else None,
            "acct_start": start, "acct_stop": stop, "last_interim": None,
            "rat_type": _limit(_opt(r, "rat"), 16, "rat"), "cell_id": _limit(_opt(r, "cell_id"), 64, "cell_id"),
            "source_record_ref": ref}


def _nat(r, ctx, ref):
    p0, p1 = norm.port(_opt(r, "port_start"), "port_start"), norm.port(_opt(r, "port_end"), "port_end")
    if p0 > p1:
        raise norm.NormalizationError("invalid_port", "port_start > port_end")
    start = time_of(r.get("alloc_start"), ctx.timezone, "alloc_start")
    end = time_of(r.get("alloc_end"), ctx.timezone, "alloc_end") if _opt(r, "alloc_end") else None
    if end is not None and end < start:
        raise norm.NormalizationError("end_before_start", "alloc_end before alloc_start")
    return {"operator_id": ctx.operator_id, "nat_device": _limit(_opt(r, "nat_device") or "cgnat", 100, "nat_device"),
            "realm": None, "private_ip": norm.ip(_opt(r, "private_ip"), "private_ip"), "private_port": None,
            "public_ip": norm.ip(_opt(r, "public_ip"), "public_ip"), "port_start": p0, "port_end": p1,
            "protocol": norm.protocol(_opt(r, "protocol")) if _opt(r, "protocol") else None,
            "alloc_start": start, "alloc_end": end, "event_kind": "pba" if p0 < p1 else "session",
            "source_record_ref": ref}


def _flow(r, ctx, ref):
    start = time_of(r.get("start_time"), ctx.timezone, "start_time")
    end = time_of(r.get("end_time"), ctx.timezone, "end_time")
    if end < start:
        raise norm.NormalizationError("end_before_start", "end_time before start_time")
    msisdn, imsi, imei = _ident(r, ctx)
    domain = _opt(r, "domain").lower() or None
    if domain and (len(domain) > 253 or " " in domain):
        raise norm.NormalizationError("invalid_domain", f"{domain[:60]!r}")
    source = _opt(r, "domain_source").lower() or ("observed" if domain else "")
    if domain and source not in DOMAIN_SOURCES:
        raise norm.NormalizationError("invalid_domain_source", f"{source!r}; use one of {DOMAIN_SOURCES}")
    return {"operator_id": ctx.operator_id, "source_type": "prop", "session_start": start, "session_end": end,
            "subscriber_ip": norm.ip(_opt(r, "subscriber_ip"), "subscriber_ip"),
            "subscriber_port": norm.port(_opt(r, "subscriber_port"), "subscriber_port", optional=True),
            "nat_public_ip": norm.ip(_opt(r, "public_ip"), "public_ip") if _opt(r, "public_ip") else None,
            "nat_public_port": norm.port(_opt(r, "public_port"), "public_port", optional=True),
            "dst_ip": norm.ip(_opt(r, "dst_ip"), "dst_ip"),
            "dst_port": norm.port(_opt(r, "dst_port"), "dst_port", optional=True),
            "dst_domain": domain, "domain_source": source if domain else None,
            "protocol": norm.protocol(_opt(r, "protocol")),
            "bytes_up": norm.counter(_opt(r, "bytes_up"), "bytes_up"),
            "bytes_down": norm.counter(_opt(r, "bytes_down"), "bytes_down"),
            "packets_up": norm.counter(_opt(r, "packets_up") or "0", "packets_up"),
            "packets_down": norm.counter(_opt(r, "packets_down") or "0", "packets_down"),
            "sampling_rate": 1, "msisdn": msisdn, "imsi": imsi, "imei": imei, "imeisv": None,
            "attribution": "native" if (msisdn or imsi) else "none", "attribution_ref": None,
            "session_type": _limit(_opt(r, "session_type"), 32, "session_type"),
            "apn": _limit(_opt(r, "apn"), 100, "apn"), "rat_type": _limit(_opt(r, "rat"), 16, "rat"),
            "cell_id": _limit(_opt(r, "cell_id"), 32, "cell_id"),
            "source_record_ref": f"{ref};record_id={_opt(r, 'record_id')[:100]}"}


def _cdr(r, ctx, ref):
    kind = CALL_TYPES.get(_opt(r, "call_type").lower())
    if kind is None:
        raise norm.NormalizationError("invalid_record_type", f"{_opt(r, 'call_type')!r}; use voice, sms or data")
    direction = _opt(r, "direction").lower() or None
    if direction not in (None, "mo", "mt"):
        raise norm.NormalizationError("invalid_direction", f"{direction!r}; use MO or MT")
    if kind != "data" and direction is None:
        raise norm.NormalizationError("invalid_direction", "voice and SMS records need MO or MT")
    b = _opt(r, "b_number")
    if kind != "data" and not b:
        raise norm.NormalizationError("invalid_b_number", "voice and SMS records need the other party")
    a, imsi, imei = _ident(r, ctx, "a_number")
    if a is None:
        raise norm.NormalizationError("invalid_msisdn", "a_number required")
    return {"operator_id": ctx.operator_id, "record_type": kind, "direction": direction, "a_msisdn": a,
            "b_number": norm.b_number(b, ctx.country_code) if b else None, "imsi": imsi, "imei": imei,
            "start_time": time_of(r.get("start_time"), ctx.timezone, "start_time"),
            "duration_s": norm.counter(_opt(r, "duration_s"), "duration_s", norm.INT_MAX),
            "cell_id": _limit(_opt(r, "cell_id"), 32, "cell_id"), "lac": _limit(_opt(r, "lac"), 16, "lac"),
            "source_record_ref": f"{ref};record_id={_opt(r, 'record_id')[:100]}"}


def _artefact(r, ctx, ref):
    msisdn, imsi, imei = _ident(r, ctx)
    if not (msisdn or imsi or imei):
        raise norm.NormalizationError("missing_identity", "MSISDN, IMSI or IMEI required")
    kind = _opt(r, "artefact_type").lower()
    if kind not in ("browser_history", "app_log", "other"):
        raise norm.NormalizationError("invalid_artefact_type", f"{kind!r}; use browser_history, app_log or other")
    url = _limit(_opt(r, "url"), 2000, "url")
    host = _opt(r, "host").lower()
    if not host and url:
        m = re.match(r"^[a-z][a-z0-9+.-]*://([^/:?#]+)", url, re.IGNORECASE)
        host = m.group(1).lower() if m else ""
    return {"operator_id": ctx.operator_id, "msisdn": msisdn, "imsi": imsi, "imei": imei,
            "observed_at": time_of(r.get("observed_at"), ctx.timezone, "observed_at"), "artefact_type": kind,
            "url": url, "host": _limit(host, 253, "host"), "title": _limit(_opt(r, "title"), 300, "title"),
            "source": _limit(_opt(r, "source"), 200, "source"), "note": _limit(_opt(r, "note"), 500, "note"),
            "source_record_ref": ref}


BUILDERS = {"subscriber_profile": _subscriber, "cell_site": _cell, "aaa_session": _aaa, "nat_translation": _nat,
            "ipdr_flow": _flow, "cdr_record": _cdr, "device_artefact": _artefact}


# --------------------------------------------------------------------------- workbook reading
def open_workbook(fh: BinaryIO):
    import openpyxl
    check_archive(fh)
    try:
        return openpyxl.load_workbook(fh, read_only=True, data_only=True)
    except Exception as exc:                    # openpyxl raises many types for a broken file
        raise WorkbookError(f"the workbook cannot be read: {type(exc).__name__}: {exc}") from None


def sheet_rows(ws) -> tuple[list, list[tuple[int, tuple]]]:
    """Header and the non-empty data rows (with their 1-based row numbers) of a sheet."""
    it = ws.iter_rows(values_only=True)
    header: list = []
    for row in it:
        if row and any(c not in (None, "") for c in row):
            header = list(row)
            break
    data = []
    for n, row in enumerate(it, start=2):
        if row and any(c not in (None, "") for c in row):
            data.append((n, row))
    return header, data


def key_values(ws) -> dict[str, str]:
    """A two-column sheet (field | value) → {field: value text}; header_key on the field names."""
    out = {}
    for row in ws.iter_rows(values_only=True):
        if row and len(row) >= 2 and row[0] not in (None, ""):
            out[header_key(row[0])] = text_of(row[1])
    return out


def control_totals(wb) -> dict[str, int] | None:
    if CONTROL_SHEET not in wb.sheetnames:
        return None
    header, rows = sheet_rows(wb[CONTROL_SHEET])
    cols = _columns(header, {"sheet": ("sheet_name",), "rows": ("data_rows", "row_count", "records")})
    if set(cols) != {"sheet", "rows"}:
        raise WorkbookError(f"{CONTROL_SHEET}: columns 'sheet' and 'rows' are required")
    out = {}
    for _, r in rows:
        name, count = text_of(r[cols["sheet"]]), text_of(r[cols["rows"]])
        if not count.isdigit():
            raise WorkbookError(f"{CONTROL_SHEET}: row count for {name!r} is not a whole number: {count!r}")
        out[name] = int(count)
    return out


def _excerpt(header: list, row: tuple) -> str:
    return " | ".join(f"{text_of(h)}={text_of(v)}" for h, v in zip(header, row) if v not in (None, ""))


class CaseWorkbookParser:
    name = "case_workbook"
    version = "1.0.0"
    data_kind = "case_workbook"
    target_table = "ipdr_flow"           # main table; the workbook also fills the tables in SHEETS
    binary = True

    def parse(self, fh: BinaryIO, ctx: ParseContext, stats: ParseStats) -> Iterator[Item]:
        wb = open_workbook(fh)
        try:
            present = [s for s in SHEETS if s in wb.sheetnames]
            if not present:
                raise WorkbookError(f"no evidence sheet found; expected one or more of {', '.join(SHEETS)}")
            totals = control_totals(wb)
            plan = []
            for sheet in present:
                table, spec, required = SHEETS[sheet]
                header, rows = sheet_rows(wb[sheet])
                cols = _columns(header, spec)
                missing = [c for c in required if c not in cols]
                if missing:
                    raise WorkbookError(f"sheet {sheet}: missing required column(s) {', '.join(missing)}")
                if totals is not None and sheet in totals and totals[sheet] != len(rows):
                    raise WorkbookError(f"sheet {sheet} has {len(rows)} data rows but {CONTROL_SHEET} says "
                                        f"{totals[sheet]} (incomplete or altered workbook; nothing loaded)")
                plan.append((sheet, table, header, rows, cols))
            for sheet, table, header, rows, cols in plan:
                build = BUILDERS[table]
                for n, raw in rows:
                    stats.received += 1
                    ref = f"sheet:{sheet};row:{n}"
                    r = {c: raw[i] if i < len(raw) else None for c, i in cols.items()}
                    try:
                        values = build(r, ctx, ref)
                    except norm.NormalizationError as exc:
                        stats.rejected += 1
                        yield Reject.make(ref, exc.code, exc.detail, _excerpt(header, raw))
                        continue
                    stats.parsed += 1
                    yield Row(table, values)
        finally:
            wb.close()


def reference_rows(wb, sheet: str) -> list[list[str]]:
    """Rows of a reference sheet as text (for the GeoIP / threat-intel loaders), header excluded."""
    if sheet not in wb.sheetnames:
        return []
    _, rows = sheet_rows(wb[sheet])
    return [[text_of(c) for c in r] for _, r in rows]
