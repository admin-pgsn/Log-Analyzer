"""CSV parser.

- Encoding: the `encoding` option if given; otherwise UTF-8 / UTF-16 by BOM, else UTF-8.
  There is no guessing; other encodings must be specified explicitly.
- Delimiter: the `csv_delimiter` option (default ","). It is not sniffed.
- The `header_row`-th record (default 1) is the header; records above it are skipped.
  Row number = physical line on which the record starts (line 1 = first line of the file).
- Strict quoting: malformed quoting stops the file (ParseError), because realigning
  columns after a quoting error would be guesswork.
"""

import codecs
import csv
import io
from collections.abc import Iterator
from pathlib import Path

from app.cdr.parsers.base_parser import ParsedRow, ParseError, ParseOptions, RowIssue, check_header

BOMS = ((codecs.BOM_UTF8, "utf-8-sig"), (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"))


def _detect_encoding(path: Path, requested: str | None) -> str:
    with path.open("rb") as handle:
        head = handle.read(4)
    if requested:
        # An explicit UTF-8 must not keep the BOM as part of the first header name.
        if codecs.lookup(requested).name == "utf-8" and head.startswith(codecs.BOM_UTF8):
            return "utf-8-sig"
        return requested
    for bom, encoding in BOMS:
        if head.startswith(bom):
            return encoding
    return "utf-8"


class CsvParser:
    name = "csv"
    version = "1"
    row_number_definition = "physical line where the record starts (header = line 1)"

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        encoding = _detect_encoding(path, options.encoding)
        reader = None
        try:
            with io.open(path, encoding=encoding, newline="", errors="strict") as handle:
                reader = csv.reader(handle, delimiter=options.csv_delimiter, strict=True)
                try:
                    for _ in range(max(1, options.header_row) - 1):
                        next(reader)  # preamble rows above the header (kept in the evidence file)
                    header = next(reader)
                except StopIteration:
                    raise ParseError("NO_HEADER", f"The file has no header at row {options.header_row}.") from None
                check_header(header)
                while True:
                    start_line = reader.line_num + 1
                    try:
                        cells = next(reader)
                    except StopIteration:
                        return
                    values = {name: (cells[i] if i < len(cells) else None)
                              for i, name in enumerate(header)}
                    issues = []
                    if len(cells) != len(header) and any(c.strip() for c in cells):
                        issues.append(RowIssue(
                            "COLUMN_COUNT_MISMATCH",
                            f"Row has {len(cells)} values but the header has {len(header)}.",
                        ))
                    yield ParsedRow(start_line, values, issues)
        except csv.Error as exc:
            line = reader.line_num if reader is not None else None
            raise ParseError("MALFORMED_CSV", f"Malformed CSV: {exc}", line) from exc
        except UnicodeError as exc:
            raise ParseError(
                "ENCODING_ERROR",
                f"File is not valid {encoding}; specify the correct encoding.",
            ) from exc
        except LookupError as exc:
            raise ParseError("ENCODING_ERROR", f"Unknown encoding '{encoding}'.") from exc
