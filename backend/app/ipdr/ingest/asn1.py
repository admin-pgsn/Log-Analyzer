"""Minimal, strict ASN.1 BER decoder (ITU-T X.690) for charging records (SEC-20). Standard library only.

Decodes tag (class, constructed flag, number, including long-form tag numbers), definite and indefinite lengths,
and nested constructed values into ``Tlv`` nodes. Strict bounds keep a corrupt or hostile file from exhausting
memory or recursion: nesting depth, element count and lengths are checked against the available bytes, and every
violation raises ``Asn1Error`` with a stable reason code (used for ingest rejects).
"""
from __future__ import annotations

from dataclasses import dataclass, field

UNIVERSAL, APPLICATION, CONTEXT, PRIVATE = 0, 1, 2, 3
MAX_DEPTH = 16
MAX_ELEMENTS = 10_000            # per top-level record
MAX_RECORD_BYTES = 1_000_000


class Asn1Error(ValueError):
    def __init__(self, code: str, detail: str):
        super().__init__(f"{code}: {detail}")
        self.code, self.detail = code, detail


@dataclass
class Tlv:
    cls: int
    constructed: bool
    number: int
    offset: int                   # of the identifier octet, within the decoded buffer
    end: int                      # offset after the last content (or end-of-contents) octet
    value: bytes = b""            # primitive content
    children: list["Tlv"] = field(default_factory=list)

    def child(self, number: int, cls: int = CONTEXT) -> "Tlv | None":
        """The first direct child with this tag (context class by default)."""
        for c in self.children:
            if c.number == number and c.cls == cls:
                return c
        return None

    def primitive(self) -> bytes:
        if self.constructed:
            raise Asn1Error("unexpected_constructed", f"tag [{self.number}] must be primitive")
        return self.value


def header(data: bytes, pos: int, end: int) -> tuple[int, bool, int, int | None, int]:
    """Parse identifier and length octets at ``pos``: (class, constructed, number, length or None, content start)."""
    if pos >= end:
        raise Asn1Error("truncated", f"no identifier octet at offset {pos}")
    b = data[pos]
    cls, constructed, number = b >> 6, bool(b & 0x20), b & 0x1F
    pos += 1
    if number == 0x1F:                                     # long-form tag number
        number = 0
        for i in range(5):
            if pos >= end:
                raise Asn1Error("truncated", "long-form tag number runs past the end")
            octet = data[pos]
            pos += 1
            if i == 0 and octet == 0x80:
                raise Asn1Error("bad_tag", "long-form tag number with a leading zero octet")
            number = (number << 7) | (octet & 0x7F)
            if not octet & 0x80:
                break
        else:
            raise Asn1Error("bad_tag", "tag number longer than 5 octets")
        if number < 31:
            raise Asn1Error("bad_tag", f"long form used for small tag number {number}")
    if pos >= end:
        raise Asn1Error("truncated", "no length octet")
    first = data[pos]
    pos += 1
    if first == 0x80:
        if not constructed:
            raise Asn1Error("bad_length", "indefinite length on a primitive value")
        return cls, constructed, number, None, pos
    if first == 0xFF:
        raise Asn1Error("bad_length", "reserved length octet 0xFF")
    if first & 0x80:
        count = first & 0x7F
        if count > 4:
            raise Asn1Error("bad_length", f"length of {count} octets is too long")
        if pos + count > end:
            raise Asn1Error("truncated", "long-form length runs past the end")
        length = int.from_bytes(data[pos:pos + count], "big")
        pos += count
    else:
        length = first
    if pos + length > end:
        raise Asn1Error("truncated", f"value of {length} octets runs past the end (offset {pos})")
    return cls, constructed, number, length, pos


def decode_one(data: bytes, pos: int = 0, end: int | None = None, *, _depth: int = 0, _budget: list | None = None) -> Tlv:
    """Decode the element at ``pos`` (and its children)."""
    end = len(data) if end is None else end
    budget = _budget if _budget is not None else [MAX_ELEMENTS]
    budget[0] -= 1
    if budget[0] < 0:
        raise Asn1Error("too_many_elements", f"more than {MAX_ELEMENTS} elements in one record")
    if _depth > MAX_DEPTH:
        raise Asn1Error("too_deep", f"nesting deeper than {MAX_DEPTH}")
    start = pos
    cls, constructed, number, length, pos = header(data, pos, end)
    if not constructed:
        return Tlv(cls, False, number, start, pos + length, value=bytes(data[pos:pos + length]))
    node = Tlv(cls, True, number, start, 0)
    if length is not None:
        stop = pos + length
        while pos < stop:
            c = decode_one(data, pos, stop, _depth=_depth + 1, _budget=budget)
            node.children.append(c)
            pos = c.end
        node.end = stop
        return node
    while True:                                            # indefinite length: until end-of-contents 00 00
        if pos + 2 > end:
            raise Asn1Error("truncated", "indefinite-length value without end-of-contents")
        if data[pos] == 0 and data[pos + 1] == 0:
            node.end = pos + 2
            return node
        c = decode_one(data, pos, end, _depth=_depth + 1, _budget=budget)
        node.children.append(c)
        pos = c.end


def integer(raw: bytes) -> int:
    if not raw or len(raw) > 9:
        raise Asn1Error("bad_integer", f"INTEGER of {len(raw)} octets")
    return int.from_bytes(raw, "big", signed=True)


def tbcd(raw: bytes) -> str:
    """Telephony BCD (3GPP TS 29.002): two digits per octet, low nibble first; the filler 0xF is allowed only as
    the very last half-octet (odd number of digits)."""
    digits = []
    for i, b in enumerate(raw):
        for j, nib in enumerate((b & 0x0F, b >> 4)):
            if nib == 0x0F:
                if i == len(raw) - 1 and j == 1:
                    return "".join(digits)
                raise Asn1Error("bad_tbcd", f"filler digit before the end in {raw.hex()}")
            if nib > 9:
                raise Asn1Error("bad_tbcd", f"non-decimal digit 0x{nib:X} in {raw.hex()}")
            digits.append(str(nib))
    return "".join(digits)
