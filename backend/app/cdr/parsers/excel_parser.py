"""Excel parsers: XLSX (openpyxl, read-only streaming) and legacy XLS (xlrd).

- Worksheet: the `sheet_name` option, otherwise the first worksheet. Other sheets are
  not read (which sheets to import is open decision #13).
- Row `header_row` (default 1) is the header; rows above it are skipped.
  Row number = worksheet row number.
- Formulas: the value cached in the file is used; formulas are never evaluated.
- Cells become text via `cell_to_text` (ISO 8601 for dates; no ".0" on integers).
"""

from collections.abc import Iterator, Sequence
from pathlib import Path

from app.cdr.parsers.base_parser import (
    ParsedRow,
    ParseError,
    ParseOptions,
    RowIssue,
    cell_to_text,
    check_header,
)


def _rows_from_cells(rows: Iterator[tuple[int, Sequence[object]]], header_row: int = 1,
                     issues_for: dict[int, list[RowIssue]] | None = None) -> Iterator[ParsedRow]:
    try:
        number, header_cells = next(rows)
        while number < header_row:
            number, header_cells = next(rows)
    except StopIteration:
        raise ParseError("NO_HEADER", f"The worksheet has no header at row {header_row}.") from None
    header = [cell_to_text(c) or "" for c in header_cells]
    while header and not header[-1].strip():
        header.pop()
    if not header:
        raise ParseError("NO_HEADER", "The header row is empty.", 1)
    check_header(header)

    for row_number, cells in rows:
        texts = [cell_to_text(c) for c in cells]
        values = {name: (texts[i] if i < len(texts) else None) for i, name in enumerate(header)}
        issues = list((issues_for or {}).get(row_number, []))
        extra = [t for t in texts[len(header):] if t is not None and t.strip()]
        if extra:
            issues.append(RowIssue("COLUMN_COUNT_MISMATCH",
                                   f"Row has {len(extra)} value(s) beyond the header columns."))
        yield ParsedRow(row_number, values, issues)


class XlsxParser:
    name = "xlsx"
    version = "1"
    row_number_definition = "worksheet row number (header = row 1)"

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        from openpyxl import load_workbook

        try:
            workbook = load_workbook(path, read_only=True, data_only=True)
        except Exception as exc:  # openpyxl raises many types for corrupt files
            raise ParseError("UNREADABLE_WORKBOOK", f"Cannot open workbook: {exc}") from exc
        try:
            if options.sheet_name is not None:
                if options.sheet_name not in workbook.sheetnames:
                    raise ParseError("SHEET_NOT_FOUND", f"Worksheet '{options.sheet_name}' not found.")
                sheet = workbook[options.sheet_name]
            else:
                sheet = workbook.worksheets[0]
            rows = enumerate(sheet.iter_rows(values_only=True), start=1)
            yield from _rows_from_cells(rows, max(1, options.header_row))
        finally:
            workbook.close()


class XlsParser:
    name = "xls"
    version = "1"
    row_number_definition = "worksheet row number (header = row 1)"

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        import xlrd

        try:
            book = xlrd.open_workbook(str(path), on_demand=True)
        except Exception as exc:
            raise ParseError("UNREADABLE_WORKBOOK", f"Cannot open workbook: {exc}") from exc
        try:
            try:
                sheet = (book.sheet_by_name(options.sheet_name) if options.sheet_name is not None
                         else book.sheet_by_index(0))
            except xlrd.XLRDError as exc:
                raise ParseError("SHEET_NOT_FOUND", str(exc)) from exc

            issues: dict[int, list[RowIssue]] = {}

            def cells() -> Iterator[tuple[int, list[object]]]:
                for index in range(sheet.nrows):
                    row = []
                    for col, cell in enumerate(sheet.row(index)):
                        if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                            row.append(None)
                        elif cell.ctype == xlrd.XL_CELL_DATE:
                            row.append(xlrd.xldate_as_datetime(cell.value, book.datemode))
                        elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                            row.append(bool(cell.value))
                        elif cell.ctype == xlrd.XL_CELL_ERROR:
                            row.append(None)
                            issues.setdefault(index + 1, []).append(RowIssue(
                                "CELL_ERROR", f"Cell in column {col + 1} contains an Excel error.",
                                source_value=xlrd.error_text_from_code.get(cell.value),
                            ))
                        else:
                            row.append(cell.value)
                    yield index + 1, row

            yield from _rows_from_cells(cells(), max(1, options.header_row), issues)
        finally:
            book.release_resources()
