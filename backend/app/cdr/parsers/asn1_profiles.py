"""ASN.1 decoding profiles: team-supplied, version-specific configuration.

A profile is `<ASN1_PROFILE_DIR>/<name>.json` plus the ASN.1 module files it lists (in
the same folder). Nothing operator- or release-specific is built in: the schema, record
type, encoding, framing and any value decoders come from the profile.

    {
      "description": "Operator X PS CDRs, 3GPP TS 32.298 Rel-16 (as delivered)",
      "specification": "3GPP TS 32.298 V16.x.0",      // free text, provenance only
      "modules": ["GPRSChargingDataTypes.asn"],         // ASN.1 source files
      "record_type": "CallEventRecord",                 // top-level type of one record
      "codec": "ber",              // ber | der | per | uper | oer | xer | jer
      "framing": "stream",         // stream: records back to back | single: one value
      "records_path": [],          // single: path to the SEQUENCE OF records in the value
      "header_bytes": 0,           // fixed-size vendor file header to skip (if any)
      "padding_bytes": [],         // e.g. ["00", "ff"]: filler bytes between records
      "value_decoders": {"servedMSISDN": "isdn_address_string"},  // field path -> decoder
      "timestamp_century": 2000,   // required only by bcd_timestamp_3gpp
      "schema_compat": ["class_field_open_types"],      // see SCHEMA_COMPAT below
      "derived_columns": {"a_number": ["moCallRecord.servedMSISDN", "mtCallRecord.callingNumber"],
                          "record_kind": ["$choice"]},  // first non-empty source wins
      "choice_labels": {"moCallRecord": "MO call"}      // text used for "$choice"
    }

Framing `ts32297`: 3GPP TS 32.297 CDR file (file header, then each CDR preceded by a 4- or
5-octet CDR header). See asn1_parser for the exact checks.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

CODECS = ("ber", "der", "per", "uper", "oer", "xer", "jer")
STREAM_CODECS = ("ber", "der", "per", "uper", "oer")  # self-delimiting via decode_with_length
FRAMINGS = ("stream", "single", "ts32297")
# TS 32.297 §6.1.2.4 data record format values per codec.
TS32297_RECORD_FORMAT = {"ber": 1, "der": 1, "uper": 2, "per": 3, "xer": 4}
# Schema compatibility normalisations for asn1tools (opt-in per profile):
# class_field_open_types: the information-object-class field references used by the
#   3GPP charging modules (X.721 DMI-EXTENSION, TS 29.002 MAP-EXTENSION, X.711 CMIP-AVA):
#   the id field becomes OBJECT IDENTIFIER and the value field an open type (ANY). Only
#   these three classes are rewritten; everything else is compiled verbatim.
SCHEMA_COMPAT = ("class_field_open_types",)
_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


class ProfileError(ValueError):
    pass


@dataclass(frozen=True)
class Asn1Profile:
    name: str
    path: Path
    modules: tuple[Path, ...]
    record_type: str
    codec: str
    framing: str
    records_path: tuple[str, ...] = ()
    header_bytes: int = 0
    padding_bytes: frozenset[int] = frozenset()
    value_decoders: dict[str, str] = field(default_factory=dict)
    timestamp_century: int | None = None
    description: str = ""
    specification: str = ""
    schema_compat: tuple[str, ...] = ()
    derived_columns: dict = field(default_factory=dict)
    choice_labels: dict = field(default_factory=dict)

    def provenance(self) -> dict:
        digest = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()  # noqa: E731
        return {
            "asn1_profile": self.name, "codec": self.codec, "framing": self.framing,
            "schema_compat": list(self.schema_compat),
            "record_type": self.record_type, "specification": self.specification,
            "profile_sha256": digest(self.path),
            "modules_sha256": {m.name: digest(m) for m in self.modules},
        }


def _load(directory: Path, name: str) -> Asn1Profile:
    from app.cdr.parsers.asn1_values import VALUE_DECODERS

    if not _NAME.fullmatch(name or ""):
        raise ProfileError(f"Invalid ASN.1 profile name '{name}'.")
    root = directory.resolve()
    path = (root / f"{name}.json").resolve()
    if not path.is_relative_to(root) or not path.is_file():
        raise ProfileError(f"ASN.1 profile '{name}' not found.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ProfileError(f"ASN.1 profile '{name}' is not valid JSON: {exc}") from exc

    modules = []
    for module in data.get("modules") or []:
        module_path = (root / module).resolve()
        if not module_path.is_relative_to(root) or not module_path.is_file():
            raise ProfileError(f"ASN.1 module '{module}' of profile '{name}' not found.")
        modules.append(module_path)
    if not modules:
        raise ProfileError(f"ASN.1 profile '{name}' lists no modules.")
    codec, framing = data.get("codec"), data.get("framing", "stream")
    if codec not in CODECS:
        raise ProfileError(f"Profile '{name}': codec must be one of {', '.join(CODECS)}.")
    if framing not in FRAMINGS:
        raise ProfileError(f"Profile '{name}': framing must be 'stream', 'single' or 'ts32297'.")
    if framing == "ts32297" and codec not in TS32297_RECORD_FORMAT:
        raise ProfileError(f"Profile '{name}': codec '{codec}' has no TS 32.297 data record format.")
    compat = tuple(data.get("schema_compat") or ())
    if set(compat) - set(SCHEMA_COMPAT):
        raise ProfileError(f"Profile '{name}': unknown schema_compat {sorted(set(compat) - set(SCHEMA_COMPAT))}.")
    derived = {str(k): [str(s) for s in v] for k, v in (data.get("derived_columns") or {}).items()}
    if any(not v for v in derived.values()):
        raise ProfileError(f"Profile '{name}': every derived column needs at least one source.")
    if framing == "stream" and codec not in STREAM_CODECS:
        raise ProfileError(f"Profile '{name}': codec '{codec}' cannot be split as a stream; use 'single'.")
    if not data.get("record_type"):
        raise ProfileError(f"Profile '{name}': record_type is required.")
    decoders = dict(data.get("value_decoders") or {})
    unknown = sorted(set(decoders.values()) - set(VALUE_DECODERS))
    if unknown:
        raise ProfileError(f"Profile '{name}': unknown value decoder(s) {', '.join(unknown)}.")
    century = data.get("timestamp_century")
    if "bcd_timestamp_3gpp" in decoders.values() and century not in (1900, 2000, 2100):
        raise ProfileError(f"Profile '{name}': bcd_timestamp_3gpp needs timestamp_century (e.g. 2000); "
                           "the specification does not encode the century.")
    try:
        padding = frozenset(int(b, 16) for b in data.get("padding_bytes") or [])
        header = int(data.get("header_bytes") or 0)
    except (TypeError, ValueError) as exc:
        raise ProfileError(f"Profile '{name}': padding_bytes/header_bytes invalid.") from exc
    if header < 0 or any(b > 255 for b in padding):
        raise ProfileError(f"Profile '{name}': padding_bytes/header_bytes out of range.")
    return Asn1Profile(
        name=name, path=path, modules=tuple(modules), record_type=data["record_type"],
        codec=codec, framing=framing, records_path=tuple(data.get("records_path") or ()),
        header_bytes=header, padding_bytes=padding, value_decoders=decoders,
        timestamp_century=century, description=data.get("description", ""),
        schema_compat=compat, derived_columns=derived,
        choice_labels={str(k): str(v) for k, v in (data.get("choice_labels") or {}).items()},
        specification=data.get("specification", ""),
    )


def load_profile(directory: Path, name: str) -> Asn1Profile:
    return _load(directory, name)


def list_profiles(directory: Path) -> list[dict]:
    """Valid profiles (name, description, specification, codec); invalid ones are listed
    with their error so configuration problems are visible."""
    if not directory.is_dir():
        return []
    result = []
    for path in sorted(directory.glob("*.json")):
        try:
            profile = _load(directory, path.stem)
            result.append({"name": profile.name, "description": profile.description,
                           "specification": profile.specification, "codec": profile.codec,
                           "framing": profile.framing, "error": None})
        except ProfileError as exc:
            result.append({"name": path.stem, "description": "", "specification": "",
                           "codec": None, "framing": None, "error": str(exc)})
    return result


_CLASSES = r"(?:DMI-EXTENSION|MAP-EXTENSION|CMIP-AVA)"
_CLASS_ID = re.compile(_CLASSES + r"\s*\.&(?:id|extensionId)\s*\(\s*\{[\s,]*\.\.\.\s*\}\s*\)")
_CLASS_VALUE = re.compile(_CLASSES + r"\s*\.&(?:Value|ExtensionType)\s*\(\s*\{[\s,]*\.\.\.\s*\}\s*"
                          r"(?:\{\s*@[\w.-]+\s*\}\s*)?\)")


def normalise_class_fields(text: str) -> str:
    """class_field_open_types (see SCHEMA_COMPAT)."""
    return _CLASS_VALUE.sub("ANY", _CLASS_ID.sub("OBJECT IDENTIFIER", text))


@lru_cache(maxsize=16)
def _compile(modules: tuple[str, ...], stamps: tuple[float, ...], codec: str, compat: tuple[str, ...] = ()):
    import asn1tools

    if not compat:
        return asn1tools.compile_files(list(modules), codec)
    texts = [Path(m).read_text(encoding="latin-1") for m in modules]
    if "class_field_open_types" in compat:
        texts = [normalise_class_fields(t) for t in texts]
    return asn1tools.compile_string("\n".join(texts), codec)


def compile_profile(profile: Asn1Profile):
    """Compiled asn1tools specification (cached; recompiled when a module changes)."""
    return _compile(tuple(str(m) for m in profile.modules),
                    tuple(m.stat().st_mtime for m in profile.modules), profile.codec, profile.schema_compat)
