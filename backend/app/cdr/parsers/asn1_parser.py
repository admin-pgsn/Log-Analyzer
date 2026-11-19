"""ASN.1 parser (schema-driven, via asn1tools).

The decoding rules come entirely from the selected profile (app.cdr.parsers.asn1_profiles):
ASN.1 modules, record type, codec (BER/DER/PER/UPER/OER/XER/JER), framing and optional
value decoders. Each decoded record becomes one row of flattened columns named after
the schema's identifiers (app.cdr.parsers.asn1_values). Mapping those columns to contract
fields is done in the field-mapping step, so no field meaning is assumed here.

Row number = ordinal of the record in the file (first record = 1).
Framing:
- stream: records back to back (after `header_bytes`, skipping `padding_bytes` between
  records); each record is read with asn1tools decode_with_length.
- single: the file is one value of `record_type`; `records_path` points to the
  SEQUENCE OF records inside it (empty path: the value itself is one record).
A decoding failure stops the file (ParseError with the byte offset): realigning a binary
stream after a corrupt record would be guesswork.
"""

from collections.abc import Iterator
from pathlib import Path

from app.cdr.core.config import get_settings
from app.cdr.parsers.asn1_profiles import (
    TS32297_RECORD_FORMAT,
    Asn1Profile,
    ProfileError,
    compile_profile,
    load_profile,
)
from app.cdr.parsers.asn1_values import to_columns
from app.cdr.parsers.base_parser import ParsedRow, ParseError, ParseOptions, RowIssue


def resolve_profile(options: ParseOptions) -> Asn1Profile:
    if not options.asn1_profile:
        raise ParseError("ASN1_PROFILE_REQUIRED", "Select an ASN.1 profile for this file.")
    try:
        return load_profile(get_settings().asn1_profile_dir, options.asn1_profile)
    except ProfileError as exc:
        raise ParseError("ASN1_PROFILE_INVALID", str(exc)) from exc


class Asn1Parser:
    name = "asn1"
    version = "1"
    row_number_definition = "ordinal of the decoded record in the file (first record = 1)"

    def provenance(self, options: ParseOptions) -> dict:
        return resolve_profile(options).provenance()

    def parse(self, path: Path, options: ParseOptions) -> Iterator[ParsedRow]:
        profile = resolve_profile(options)
        try:
            spec = compile_profile(profile)
        except Exception as exc:  # asn1tools raises ParseError/CompileError subclasses
            raise ParseError("ASN1_SCHEMA_ERROR", f"ASN.1 modules could not be compiled: {exc}") from exc
        if profile.record_type not in spec.types:
            raise ParseError("ASN1_SCHEMA_ERROR", f"Type '{profile.record_type}' is not defined in the modules.")
        data = path.read_bytes()
        if profile.header_bytes > len(data):
            raise ParseError("ASN1_DECODE_ERROR", "File is shorter than the configured header.")
        records = (self._stream(spec, profile, data) if profile.framing == "stream"
                   else self._ts32297(spec, profile, data) if profile.framing == "ts32297"
                   else self._single(spec, profile, data))
        for ordinal, value in enumerate(records, start=1):
            columns, problems = to_columns(value, profile.value_decoders, profile.timestamp_century)
            if profile.derived_columns:
                columns.update(_derived(value, columns, profile))
            issues = [RowIssue("ASN1_VALUE_DECODE_ERROR", message, column, raw)
                      for column, raw, message in problems]
            yield ParsedRow(ordinal, columns, issues)

    @staticmethod
    def _stream(spec, profile: Asn1Profile, data: bytes) -> Iterator[object]:
        offset = profile.header_bytes
        while offset < len(data):
            if data[offset] in profile.padding_bytes:
                offset += 1
                continue
            try:
                value, length = spec.decode_with_length(profile.record_type, data[offset:])
            except Exception as exc:
                raise ParseError("ASN1_DECODE_ERROR", f"Record at byte offset {offset} could not be "
                                 f"decoded as {profile.record_type}: {exc}") from exc
            if length <= 0:
                raise ParseError("ASN1_DECODE_ERROR", f"Zero-length record at byte offset {offset}.")
            yield value
            offset += length

    @staticmethod
    def _ts32297(spec, profile: Asn1Profile, data: bytes) -> Iterator[object]:
        """3GPP TS 32.297 §6.1 CDR file. File header: octets 1-4 file length, 5-8 header length
        (total octets of the file header), 19-22 number of CDRs; big-endian. Each CDR is
        preceded by a CDR header of 4 octets, or 5 when the 3-bit Release Identifier is 7
        (extension octet). Octets 1-2 = CDR length excluding the header. Octet 3 carries the
        Release Identifier (3 bits) then the Version Identifier (5 bits); octet 4 the Data
        Record Format (3 bits) then the TS number (5 bits); the first field listed is read from
        the most significant bits. The Data Record Format must match the profile codec."""
        if len(data) < 8:
            raise ParseError("ASN1_DECODE_ERROR", "File is too short for a TS 32.297 file header.")
        file_length = int.from_bytes(data[0:4], "big")
        header_length = int.from_bytes(data[4:8], "big")
        declared = int.from_bytes(data[18:22], "big") if len(data) >= 22 else None
        if header_length < 22 or header_length > len(data):
            raise ParseError("ASN1_DECODE_ERROR", f"TS 32.297 header length {header_length} is invalid "
                             f"for a file of {len(data)} octets.")
        if file_length > len(data):
            raise ParseError("ASN1_DECODE_ERROR", f"TS 32.297 file length {file_length} exceeds the "
                             f"{len(data)} octets received (truncated file).")
        expected = TS32297_RECORD_FORMAT[profile.codec]
        offset, count = header_length, 0
        end = file_length or len(data)
        while offset < end:
            if end - offset < 4:
                raise ParseError("ASN1_DECODE_ERROR", f"Truncated CDR header at byte offset {offset}.")
            length = int.from_bytes(data[offset:offset + 2], "big")
            release, record_format = data[offset + 2] >> 5, data[offset + 3] >> 5
            header = 5 if release == 7 else 4
            if record_format != expected:
                raise ParseError("ASN1_DECODE_ERROR", f"CDR header at byte offset {offset} declares data "
                                 f"record format {record_format}; profile codec {profile.codec} is format {expected}.")
            body = data[offset + header:offset + header + length]
            if len(body) != length:
                raise ParseError("ASN1_DECODE_ERROR", f"CDR at byte offset {offset} is truncated "
                                 f"({len(body)} of {length} octets).")
            try:
                value = spec.decode(profile.record_type, body)
            except Exception as exc:
                raise ParseError("ASN1_DECODE_ERROR", f"CDR at byte offset {offset} could not be decoded "
                                 f"as {profile.record_type}: {exc}") from exc
            count += 1
            yield value
            offset += header + length
        if declared not in (None, count, 0xFFFFFFFF):
            raise ParseError("ASN1_CDR_COUNT_MISMATCH", f"File header declares {declared} CDRs; {count} found.")

    @staticmethod
    def _single(spec, profile: Asn1Profile, data: bytes) -> Iterator[object]:
        try:
            value = spec.decode(profile.record_type, data[profile.header_bytes:])
        except Exception as exc:
            raise ParseError("ASN1_DECODE_ERROR", f"File could not be decoded as {profile.record_type}: {exc}") from exc
        for step in profile.records_path:
            if isinstance(value, dict) and step in value:
                value = value[step]
            elif isinstance(value, tuple) and len(value) == 2 and value[0] == step:
                value = value[1]
            else:
                raise ParseError("ASN1_DECODE_ERROR", f"records_path step '{step}' not found in the value.")
        yield from (value if isinstance(value, list) else [value])


def _derived(value, columns: dict, profile: Asn1Profile) -> dict:
    """Profile-defined unified columns: first non-empty source column wins; "$choice" is the
    top-level CHOICE alternative (optionally relabelled by choice_labels)."""
    choice = value[0] if isinstance(value, tuple) and len(value) == 2 and isinstance(value[0], str) else None
    out = {}
    for name, sources in profile.derived_columns.items():
        result = None
        for source in sources:
            candidate = (profile.choice_labels.get(choice, choice) if source == "$choice" else columns.get(source))
            if candidate not in (None, "", "NULL"):
                result = candidate
                break
        out[name] = result
    return out
