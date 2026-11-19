"""D3-01: cell tower identifier normalisation (plan section 5.3, PROPOSED contract C-02).

Pure function, no I/O. Values are read in the **declared** base (decimal or hexadecimal);
encodings are never guessed. MNC keeps its leading zeros exactly as supplied. Errors carry a
field name and an error code only - never the offending value.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

Generation = Literal["2G", "3G", "4G", "5G"]
Base = Literal["dec", "hex"]

GENERATIONS: tuple[str, ...] = ("2G", "3G", "4G", "5G")

# Bit widths per identifier kind (plan section 5.3).
_CELL_KIND_BITS = {"ci16": 16, "cid16": 16, "ucid28": 28, "eci28": 28, "nci36": 36}
_AREA_BITS = {"2G": 16, "3G": 16, "4G": 16, "5G": 24}
_DEFAULT_KIND = {"2G": "ci16", "4G": "eci28", "5G": "nci36"}
_ALLOWED_KINDS = {"2G": {"ci16"}, "3G": {"cid16", "ucid28"}, "4G": {"eci28"}, "5G": {"nci36"}}
# Reserved LAC values (PROPOSED list, plan section 5.3 step 4).
RESERVED_LAC = frozenset({0, 0xFFFE})
GNB_ID_BITS_RANGE = range(22, 33)


class TowerKeyError(ValueError):
    """A value could not be normalised. Carries no identifier values."""

    def __init__(self, field: str, code: str) -> None:
        super().__init__(f"{field}: {code}")
        self.field = field
        self.code = code


@dataclass(frozen=True)
class TowerKey:
    generation: str
    mcc: str
    mnc: str
    area_code_type: str
    area_code: int | None
    cell_id_kind: str
    cell_identity: int
    site_id: int | None
    local_cell_id: int | None
    logical_key: str


def _digits(value: object, field: str, base: Base) -> str:
    if value is None:
        raise TowerKeyError(field, "missing")
    text = str(value).strip()
    if not text:
        raise TowerKeyError(field, "missing")
    if base == "hex":
        if text[:2].lower() == "0x":
            text = text[2:]
        allowed = "0123456789abcdefABCDEF"
    else:
        allowed = "0123456789"
    # ASCII only: str.isdigit() would accept other scripts' digits.
    if not text or any(ch not in allowed for ch in text):
        raise TowerKeyError(field, "invalid_digits")
    return text


def parse_identifier(value: object, field: str, base: Base, bits: int) -> int:
    """Parse one numeric identifier in the declared base and range-check it."""
    if base not in ("dec", "hex"):
        raise TowerKeyError(field, "unknown_base")
    number = int(_digits(value, field, base), 16 if base == "hex" else 10)
    if number >= (1 << bits):
        raise TowerKeyError(field, "out_of_range")
    return number


def _mcc(value: object) -> str:
    text = _digits(value, "mcc", "dec")
    if len(text) != 3:
        raise TowerKeyError("mcc", "invalid_length")
    return text


def _mnc(value: object) -> str:
    text = _digits(value, "mnc", "dec")
    if len(text) not in (2, 3):
        raise TowerKeyError("mnc", "invalid_length")
    return text  # leading zeros kept exactly as supplied


def normalise(
    generation: object,
    mcc: object,
    mnc: object,
    area_code: object,
    cell_identity: object,
    *,
    cell_id_kind: object = None,
    area_code_base: Base = "dec",
    cell_identity_base: Base = "dec",
    gnb_id_bits: int | None = None,
) -> TowerKey:
    """Normalise one tower identifier set into a canonical :class:`TowerKey`."""
    gen = str(generation or "").strip().upper()
    if gen not in GENERATIONS:
        raise TowerKeyError("generation", "unknown_generation")
    mcc_s = _mcc(mcc)
    mnc_s = _mnc(mnc)

    kind = str(cell_id_kind).strip().lower() if cell_id_kind not in (None, "") else None
    if kind is None:
        if gen == "3G":
            raise TowerKeyError("cell_id_kind", "missing")
        kind = _DEFAULT_KIND[gen]
    if kind not in _ALLOWED_KINDS[gen]:
        raise TowerKeyError("cell_id_kind", "not_allowed_for_generation")

    area_type = "LAC" if gen in ("2G", "3G") else "TAC"
    area: int | None
    if area_code is None or str(area_code).strip() == "":
        if area_type == "LAC":
            raise TowerKeyError("area_code", "missing")
        area = None  # 4G/5G: TAC is an attribute, not part of the identity
    else:
        area = parse_identifier(area_code, "area_code", area_code_base, _AREA_BITS[gen])
        if area_type == "LAC" and area in RESERVED_LAC:
            raise TowerKeyError("area_code", "reserved_value")

    cell = parse_identifier(
        cell_identity, "cell_identity", cell_identity_base, _CELL_KIND_BITS[kind]
    )

    site_id: int | None = None
    local_cell_id: int | None = None
    if kind == "ucid28":
        site_id, local_cell_id = cell >> 16, cell & 0xFFFF  # RNC-ID, C-ID
    elif kind == "eci28":
        site_id, local_cell_id = cell >> 8, cell & 0xFF  # eNodeB ID, cell
    elif kind == "nci36" and gnb_id_bits is not None:
        # The gNB ID length is operator configuration (C-02) and never assumed.
        if gnb_id_bits not in GNB_ID_BITS_RANGE:
            raise TowerKeyError("gnb_id_bits", "out_of_range")
        local_bits = 36 - gnb_id_bits
        site_id, local_cell_id = cell >> local_bits, cell & ((1 << local_bits) - 1)

    plmn = f"{gen}:{mcc_s}-{mnc_s}"
    if gen == "2G":
        key = f"{plmn}:LAC={area}:CI={cell}"
    elif gen == "3G":
        label = "CID16" if kind == "cid16" else "UCID"
        key = f"{plmn}:LAC={area}:{label}={cell}"
    elif gen == "4G":
        key = f"{plmn}:ECI={cell}"
    else:
        key = f"{plmn}:NCI={cell}"

    return TowerKey(
        generation=gen,
        mcc=mcc_s,
        mnc=mnc_s,
        area_code_type=area_type,
        area_code=area,
        cell_id_kind=kind,
        cell_identity=cell,
        site_id=site_id,
        local_cell_id=local_cell_id,
        logical_key=key,
    )


# Logical key lookup (D3-01 Step B). Shapes exactly as built by ``normalise`` above:
#   2G  "2G:<mcc>-<mnc>:LAC=<lac>:CI=<ci>"
#   3G  "3G:<mcc>-<mnc>:LAC=<lac>:CID16=<cid>"  or  "...:UCID=<ucid>"
#   4G  "4G:<mcc>-<mnc>:ECI=<eci>"
#   5G  "5G:<mcc>-<mnc>:NCI=<nci>"
# Numbers are decimal without leading zeros. Column limit: varchar(96) (migration 0004).
MAX_LOGICAL_KEY_LENGTH = 96
_LOGICAL_KEY = re.compile(
    r"([2-5]G):([0-9]{3})-([0-9]{2,3}):(?:LAC=([0-9]{1,5}):(CI|CID16|UCID)|(ECI|NCI))=([0-9]{1,11})"
)
_LABEL_KIND = {"CI": "ci16", "CID16": "cid16", "UCID": "ucid28", "ECI": "eci28", "NCI": "nci36"}


def is_logical_key(value: object) -> bool:
    """True only for a canonical logical key that ``normalise`` itself would produce.

    The candidate is split by the shapes above and rebuilt with :func:`normalise`; it is
    accepted only if the rebuilt key is identical. This rejects wrong labels for a
    generation, out-of-range or reserved values, leading zeros and any other spelling.
    """
    if not isinstance(value, str) or not 0 < len(value) <= MAX_LOGICAL_KEY_LENGTH:
        return False
    match = _LOGICAL_KEY.fullmatch(value)
    if match is None:
        return False
    generation, mcc, mnc, area, label_lac, label_other, cell = match.groups()
    try:
        key = normalise(
            generation, mcc, mnc, area, cell, cell_id_kind=_LABEL_KIND[label_lac or label_other]
        )
    except TowerKeyError:
        return False
    return key.logical_key == value
