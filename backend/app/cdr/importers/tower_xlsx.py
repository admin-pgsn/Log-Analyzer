"""D3-01: read a tower list from an XLSX workbook (owner item O3 – proposed default, see docs).

Dependency-free (standard library ``zipfile`` + ``xml.etree``): the FIRST worksheet is converted
to CSV text in memory and then validated by exactly the same rules as a CSV upload
(:func:`app.cdr.importers.tower_csv.validate_tower_csv`). The Step 5 intake has already checked the
container (ZIP structure, entry count, uncompressed size, compression ratio, required parts)
before this runs.

Conservative rules (fail closed, never guess):

* row 1 of the first worksheet is the header (same column names as the CSV, contract C-02);
* any DOCTYPE / ENTITY declaration in a workbook part is refused (no DTD processing);
* formulas are refused (cached values may be stale) – export values only;
* error cells (``#N/A`` …) are refused;
* numbers are taken exactly as stored (e.g. an MNC stored as the number ``1`` is NOT padded to
  ``01``: the row is then rejected by the normal validation – store codes as text);
* sheet row numbers are preserved, so row errors point to the spreadsheet row.

Error codes are fixed strings (``TowerFileError.code``); cell values are never echoed.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from xml.etree import ElementTree
from xml.parsers import expat

from app.cdr.importers.tower_csv import MAX_ROWS, TowerFileError

XLSX_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
MAX_PART_BYTES = 64 * 1024 * 1024  # per workbook part read for conversion
MAX_COLUMNS = 256

_MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
_REL = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
_PKG = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_CELL_REF = re.compile(r"^([A-Z]{1,3})([0-9]{1,7})$")
_DTD = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)


def _part(archive: zipfile.ZipFile, name: str, *, required: bool = True) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        if required:
            raise TowerFileError("xlsx_no_sheet") from None
        return None
    if info.file_size > MAX_PART_BYTES:
        raise TowerFileError("xlsx_too_large")
    data = archive.read(info)
    if len(data) > MAX_PART_BYTES:
        raise TowerFileError("xlsx_too_large")
    if _DTD.search(data):
        raise TowerFileError("xlsx_dtd_not_allowed")
    return data


def _forbid(*_args: object) -> None:
    raise TowerFileError("xlsx_dtd_not_allowed")


def _name(raw: str) -> str:
    # expat reports "uri}local" with the separator below; ElementTree uses "{uri}local".
    return "{" + raw if "}" in raw else raw


def _xml(data: bytes) -> ElementTree.Element:
    """Parse a workbook part with expat directly: DOCTYPE, entity declarations and external
    entities are refused by the handlers (in addition to the byte check in ``_part``), and
    parameter-entity parsing is off - no entity expansion of any kind."""
    builder = ElementTree.TreeBuilder()
    parser = expat.ParserCreate(namespace_separator="}")
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.StartDoctypeDeclHandler = _forbid
    parser.EntityDeclHandler = _forbid
    parser.UnparsedEntityDeclHandler = _forbid
    parser.ExternalEntityRefHandler = _forbid
    parser.StartElementHandler = lambda tag, attrs: builder.start(
        _name(tag), {_name(k): v for k, v in attrs.items()}
    )
    parser.EndElementHandler = lambda tag: builder.end(_name(tag))
    parser.CharacterDataHandler = builder.data
    try:
        parser.Parse(data, True)
        return builder.close()
    except expat.ExpatError:
        raise TowerFileError("xlsx_unreadable") from None


def _first_sheet_path(archive: zipfile.ZipFile) -> str:
    workbook = _xml(_part(archive, "xl/workbook.xml"))
    sheets = workbook.find(f"{_MAIN}sheets")
    first = sheets.find(f"{_MAIN}sheet") if sheets is not None else None
    rel_id = first.get(f"{_REL}id") if first is not None else None
    if not rel_id:
        raise TowerFileError("xlsx_no_sheet")
    rels = _xml(_part(archive, "xl/_rels/workbook.xml.rels"))
    for rel in rels.iter(f"{_PKG}Relationship"):
        if rel.get("Id") == rel_id:
            target = (rel.get("Target") or "").replace("\\", "/")
            path = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
            if ".." in path.split("/") or not path.endswith(".xml"):
                raise TowerFileError("xlsx_unreadable")
            return path
    raise TowerFileError("xlsx_no_sheet")


def _text(element: ElementTree.Element) -> str:
    """Text of a string item: plain ``<t>`` or rich-text runs ``<r><t>`` (phonetic runs ignored)."""
    direct = element.find(f"{_MAIN}t")
    if direct is not None:
        return direct.text or ""
    return "".join((run.findtext(f"{_MAIN}t") or "") for run in element.findall(f"{_MAIN}r"))


def _shared_strings(archive: zipfile.ZipFile) -> list[str]:
    data = _part(archive, "xl/sharedStrings.xml", required=False)
    if data is None:
        return []
    return [_text(item) for item in _xml(data).findall(f"{_MAIN}si")]


def _column(letters: str) -> int:
    index = 0
    for ch in letters:
        index = index * 26 + (ord(ch) - 64)
    return index - 1


def _cell_value(cell: ElementTree.Element, shared: list[str]) -> str:
    if cell.find(f"{_MAIN}f") is not None:
        raise TowerFileError("xlsx_formula_not_supported")
    kind = cell.get("t", "n")
    if kind == "e":
        raise TowerFileError("xlsx_cell_error")
    if kind == "inlineStr":
        inline = cell.find(f"{_MAIN}is")
        return _text(inline) if inline is not None else ""
    raw = cell.findtext(f"{_MAIN}v")
    if raw is None:
        return ""
    if kind == "s":
        try:
            return shared[int(raw)]
        except (ValueError, IndexError):
            raise TowerFileError("xlsx_unreadable") from None
    if kind == "b":
        return "TRUE" if raw.strip() == "1" else "FALSE"
    return raw.strip()  # "n" / "str" / "d": the stored text, exactly


def xlsx_to_csv(content: bytes) -> bytes:
    """CSV (UTF-8) of the first worksheet; raises :class:`TowerFileError` with a fixed code."""
    try:
        archive = zipfile.ZipFile(io.BytesIO(content))
    except (zipfile.BadZipFile, ValueError):
        raise TowerFileError("xlsx_unreadable") from None
    with archive:
        try:
            shared = _shared_strings(archive)
            sheet = _xml(_part(archive, _first_sheet_path(archive)))
        except (zipfile.BadZipFile, RuntimeError, OSError, EOFError):
            raise TowerFileError("xlsx_unreadable") from None
    data = sheet.find(f"{_MAIN}sheetData")
    rows: dict[int, dict[int, str]] = {}
    width = 0
    sheet_rows = data.findall(f"{_MAIN}row") if data is not None else []
    for position, row in enumerate(sheet_rows, start=1):
        number = int(row.get("r") or position)
        if number > MAX_ROWS + 1:
            raise TowerFileError("too_many_rows")
        cells: dict[int, str] = {}
        for index, cell in enumerate(row.findall(f"{_MAIN}c")):
            ref = cell.get("r")
            match = _CELL_REF.match(ref) if ref else None
            column = _column(match.group(1)) if match else index
            if column >= MAX_COLUMNS:
                raise TowerFileError("xlsx_too_many_columns")
            value = _cell_value(cell, shared)
            if value != "":
                cells[column] = value
                width = max(width, column + 1)
        if cells:
            rows[number] = cells
    if 1 not in rows:
        raise TowerFileError("empty_file")  # the header must be row 1
    out = io.StringIO()
    writer = csv.writer(out, lineterminator="\n")
    for number in range(1, max(rows) + 1):  # keep sheet row numbers (blank rows stay blank)
        cells = rows.get(number, {})
        writer.writerow([cells.get(c, "") for c in range(width)])
    return out.getvalue().encode("utf-8")
