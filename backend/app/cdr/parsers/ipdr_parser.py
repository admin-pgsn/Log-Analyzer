"""IPDR/XML parser (streaming, hardened).

Document structure (IPDR XML document format): root element `IPDRDoc` containing one
`IPDR` element per usage record, optionally closed by `IPDRDoc.End` whose `count`
attribute states the number of IPDR records. Namespaces and prefixes are ignored (local
names are used), so any IPDR/SP version and service namespace is read the same way.

Each IPDR record becomes one row:
- child elements → columns named by their local name; nested elements → "parent.child"
- repeated elements at the same path → "name#2", "name#3", ... (no data dropped)
- attributes of the IPDR element (e.g. xsi:type = service type) → "@<local name>";
  attributes of fields → "<field>@<local name>"
Field meanings come from the service specification and are applied in field mapping;
none are assumed here. Row number = ordinal of the IPDR element (first = 1).

Checks: root must be IPDRDoc; if IPDRDoc.End has `count`, it must equal the number of
IPDR records, otherwise the file fails (truncated or inconsistent document).
DOCTYPE/entity declarations are refused (no external entities, no expansion).
Not supported: IPDR/XDR (compact binary encoding).
"""

import xml.parsers.expat
from collections import deque
from collections.abc import Iterator
from pathlib import Path

from app.cdr.parsers.base_parser import ParsedRow, ParseError, ParseOptions

CHUNK_SIZE = 64 * 1024


def _local(name: str) -> str:
    return name.rsplit(" ", 1)[-1]


class IpdrParser:
    name = "ipdr"
    version = "1"
    row_number_definition = "ordinal of the IPDR record element (first record = 1)"

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        parser = xml.parsers.expat.ParserCreate(encoding=options.encoding, namespace_separator=" ")
        ready: deque[ParsedRow] = deque()
        state = {"depth": 0, "ordinal": 0, "row": None, "stack": [], "text": [], "end_count": None}

        def refuse_dtd(*_args) -> None:
            raise ParseError("DTD_NOT_ALLOWED", "DOCTYPE and entity declarations are not allowed.")

        def put(row: ParsedRow, key: str, value: str) -> None:
            final, n = key, 1
            while final in row.values:
                n += 1
                final = f"{key}#{n}"
            row.values[final] = value

        def start(name, attrs):
            state["depth"] += 1
            local, depth = _local(name), state["depth"]
            if depth == 1 and local != "IPDRDoc":
                raise ParseError("NOT_IPDR_DOCUMENT", f"Root element is '{local}', expected 'IPDRDoc'.")
            if depth == 2 and local == "IPDR":
                state["ordinal"] += 1
                row = ParsedRow(state["ordinal"], {})
                for key, value in attrs.items():
                    put(row, f"@{_local(key)}", value)
                state["row"], state["stack"] = row, []
            elif depth == 2 and local == "IPDRDoc.End":
                if "count" in attrs:
                    try:
                        state["end_count"] = int(attrs["count"])
                    except ValueError:
                        raise ParseError("IPDR_COUNT_MISMATCH", "IPDRDoc.End count is not a number.") from None
            elif depth > 2 and state["row"] is not None:
                state["stack"].append(local)
                field = ".".join(state["stack"])
                for key, value in attrs.items():
                    put(state["row"], f"{field}@{_local(key)}", value)
                state["text"].append([])

        def end(_name):
            depth = state["depth"]
            row = state["row"]
            if depth > 2 and row is not None:
                field = ".".join(state["stack"])
                text = "".join(state["text"].pop())
                if text.strip() or not any(k.startswith(field + ".") for k in row.values):
                    put(row, field, text)
                state["stack"].pop()
            elif depth == 2 and row is not None:
                ready.append(row)
                state["row"] = None
            state["depth"] -= 1

        def chars(data):
            if state["row"] is not None and state["text"]:
                state["text"][-1].append(data)

        parser.StartDoctypeDeclHandler = refuse_dtd
        parser.EntityDeclHandler = refuse_dtd
        parser.StartElementHandler = start
        parser.EndElementHandler = end
        parser.CharacterDataHandler = chars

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
        if state["end_count"] is not None and state["end_count"] != state["ordinal"]:
            raise ParseError("IPDR_COUNT_MISMATCH",
                             f"IPDRDoc.End count is {state['end_count']} but the document has "
                             f"{state['ordinal']} IPDR records.")
