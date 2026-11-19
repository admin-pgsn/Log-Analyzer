"""XML parser (generic record layout, streaming, hardened).

Layout (provisional until real source layouts are known, #13):
    <root>
      <record attr="...">          <- each child of the root is one record
        <field>value</field>       <- each child of a record is one field
      </record>
    </root>
Field names are local names (namespaces ignored). Record attributes are fields too.
Row number = ordinal of the record element (first record = 1).

A record containing elements nested deeper than a field, or the same field twice, gets
a row issue (the row is rejected rather than losing data silently).

Security: DOCTYPE/DTD and entity declarations are refused outright (no external
entities, no entity expansion). Parsing is incremental with constant memory per record.
"""

import xml.parsers.expat
from collections import deque
from collections.abc import Iterator
from pathlib import Path

from app.cdr.parsers.base_parser import ParsedRow, ParseError, ParseOptions, RowIssue

CHUNK_SIZE = 64 * 1024


def _local(name: str) -> str:
    return name.rsplit(" ", 1)[-1]  # "namespace-uri localname" -> "localname"


class XmlParser:
    name = "xml"
    version = "1"
    row_number_definition = "ordinal of the record element (first record = 1)"

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        parser = xml.parsers.expat.ParserCreate(encoding=options.encoding,
                                                namespace_separator=" ")
        ready: deque[ParsedRow] = deque()
        state = {"depth": 0, "ordinal": 0, "row": None, "field": None, "text": []}

        def refuse_dtd(*_args) -> None:
            raise ParseError("DTD_NOT_ALLOWED", "DOCTYPE and entity declarations are not allowed.")

        def start(name, attrs):
            state["depth"] += 1
            depth = state["depth"]
            if depth == 2:
                state["ordinal"] += 1
                row = ParsedRow(state["ordinal"], {})
                for key, value in attrs.items():
                    row.values[_local(key)] = value
                state["row"] = row
            elif depth == 3:
                state["field"] = _local(name)
                state["text"] = []
            elif depth > 3 and state["row"] is not None:
                field = state["field"]
                if not any(i.code == "NESTED_ELEMENT" and i.source_column == field
                           for i in state["row"].issues):
                    state["row"].issues.append(RowIssue(
                        "NESTED_ELEMENT",
                        f"Field '{field}' contains nested elements; only flat fields are supported.",
                        source_column=field,
                    ))

        def end(_name):
            depth = state["depth"]
            row = state["row"]
            if depth == 3 and row is not None:
                field = state["field"]
                value = "".join(state["text"])
                if field in row.values:
                    row.issues.append(RowIssue("DUPLICATE_FIELD",
                                               f"Field '{field}' appears more than once.",
                                               source_column=field, source_value=value))
                else:
                    row.values[field] = value
                state["field"] = None
            elif depth == 2 and row is not None:
                ready.append(row)
                state["row"] = None
            state["depth"] -= 1

        def text(data):
            if state["depth"] == 3:
                state["text"].append(data)

        parser.StartDoctypeDeclHandler = refuse_dtd
        parser.EntityDeclHandler = refuse_dtd
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = text

        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(CHUNK_SIZE), b""):
                    parser.Parse(chunk, False)
                    while ready:
                        yield ready.popleft()
                parser.Parse(b"", True)
                while ready:
                    yield ready.popleft()
        except xml.parsers.expat.ExpatError as exc:
            raise ParseError("MALFORMED_XML", f"Malformed XML: {exc}", exc.lineno) from exc
        except LookupError as exc:
            raise ParseError("ENCODING_ERROR", f"Unknown encoding: {exc}") from exc
