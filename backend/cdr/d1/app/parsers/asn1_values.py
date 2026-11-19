"""Decoded ASN.1 values → flat text columns, plus opt-in value decoders.

Flattening (generic, schema-driven; no field meanings):
- SEQUENCE/SET → nested keys joined with "." using the schema's identifiers
- CHOICE → "<field>.<alternative>"
- SEQUENCE OF → "<field>.<index>" (0-based)
- OCTET STRING → lowercase hex; BIT STRING → hex; INTEGER/REAL → decimal text;
  BOOLEAN → TRUE/FALSE; NULL → "NULL"; time types → ISO 8601; strings as decoded.

Value decoders are applied only to fields a profile names (exact path or glob such as
"listOfTrafficVolumes.*.dataVolumeGPRSUplink"). Each implements a public encoding:
- tbcd: TBCD-STRING, 3GPP TS 29.002 (two digits per octet, low nibble first; 1010='*',
  1011='#', 1100='a', 1101='b', 1110='c'; 1111 = filler, only allowed as the last nibble)
- isdn_address_string: ISDN-AddressString / AddressString, 3GPP TS 29.002 (first octet =
  extension/nature of address/numbering plan, followed by TBCD digits). Only the digits
  are returned; the first octet stays in the raw hex column.
- bcd_timestamp_3gpp: TimeStamp, 3GPP TS 32.298 (9 octets: YYMMDDhhmmss in BCD, ASCII
  sign '+'/'-', hhmm offset in BCD). The century is not encoded; the profile supplies it.
- utf8 / ascii: OCTET STRING containing text in that encoding.
- hex: explicit default.
"""

from datetime import date, datetime, time
from decimal import Decimal
from fnmatch import fnmatchcase

_TBCD = "0123456789*#abc"


class ValueDecodeError(ValueError):
    pass


def _tbcd(data: bytes) -> str:
    digits = []
    nibbles = [n for octet in data for n in (octet & 0x0F, octet >> 4)]
    for index, nibble in enumerate(nibbles):
        if nibble == 0x0F:
            if any(n != 0x0F for n in nibbles[index:]):
                raise ValueDecodeError("TBCD filler (F) before the last digit.")
            break
        digits.append(_TBCD[nibble])
    return "".join(digits)


def _isdn_address(data: bytes) -> str:
    if len(data) < 1:
        raise ValueDecodeError("AddressString is empty.")
    return _tbcd(data[1:])


def _bcd_pair(octet: int) -> str:
    high, low = octet >> 4, octet & 0x0F
    if high > 9 or low > 9:
        raise ValueDecodeError("Non-decimal BCD digit.")
    return f"{high}{low}"


def _bcd_timestamp(data: bytes, century: int) -> str:
    if len(data) != 9:
        raise ValueDecodeError("TS 32.298 TimeStamp must be 9 octets.")
    yy, mo, dd, hh, mi, ss = (_bcd_pair(b) for b in data[:6])
    sign = chr(data[6])
    if sign not in "+-":
        raise ValueDecodeError("TimeStamp sign octet must be ASCII '+' or '-'.")
    oh, om = _bcd_pair(data[7]), _bcd_pair(data[8])
    value = f"{century + int(yy):04d}-{mo}-{dd}T{hh}:{mi}:{ss}{sign}{oh}:{om}"
    datetime.fromisoformat(value)  # validates month/day/hour ranges
    return value


VALUE_DECODERS = {
    "hex": lambda data, **_: data.hex(),
    "tbcd": lambda data, **_: _tbcd(data),
    "isdn_address_string": lambda data, **_: _isdn_address(data),
    "bcd_timestamp_3gpp": lambda data, century, **_: _bcd_timestamp(data, century),
    "utf8": lambda data, **_: data.decode("utf-8"),
    # Unsigned big-endian binary value as decimal text, e.g. the 2-octet LocationAreaCode and
    # CellId of TS 32.298 LocationAreaAndCell (binary per TS 24.008).
    "uint_be": lambda data, **_: str(int.from_bytes(data, "big")) if data else "",
    "ascii": lambda data, **_: data.decode("ascii"),
}


def _text(value) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (int, float, Decimal)):
        return str(value)
    return str(value)


def flatten(value, prefix: str = "") -> dict[str, object]:
    """Flatten a decoded value; leaves keep their Python type (bytes for decoders)."""
    out: dict[str, object] = {}

    def walk(node, path):
        if isinstance(node, dict):
            for key, child in node.items():
                walk(child, f"{path}.{key}" if path else key)
        elif isinstance(node, tuple) and len(node) == 2 and isinstance(node[0], str):
            walk(node[1], f"{path}.{node[0]}" if path else node[0])          # CHOICE
        elif isinstance(node, tuple) and len(node) == 2 and isinstance(node[0], (bytes, bytearray)):
            out[path or "value"] = bytes(node[0])                             # BIT STRING
        elif isinstance(node, list):
            for index, child in enumerate(node):
                walk(child, f"{path}.{index}" if path else str(index))
        else:
            out[path or "value"] = node

    walk(value, prefix)
    return out


def to_columns(value, decoders: dict[str, str], century: int | None) -> tuple[dict[str, str | None], list[tuple[str, str, str]]]:
    """(columns, decode_errors[(column, raw_hex, message)])."""
    columns: dict[str, str | None] = {}
    errors: list[tuple[str, str, str]] = []
    for path, leaf in flatten(value).items():
        decoder = next((d for pattern, d in decoders.items() if fnmatchcase(path, pattern)), None)
        if decoder and isinstance(leaf, (bytes, bytearray)):
            try:
                columns[path] = VALUE_DECODERS[decoder](bytes(leaf), century=century)
            except (ValueDecodeError, UnicodeDecodeError, ValueError) as exc:
                columns[path] = bytes(leaf).hex()
                errors.append((path, bytes(leaf).hex(), f"{decoder}: {exc}"))
        else:
            columns[path] = _text(leaf)
    return columns, errors
