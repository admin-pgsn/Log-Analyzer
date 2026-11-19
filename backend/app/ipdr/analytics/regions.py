"""Indian telecom service areas (circles) for region search (SEC-D1, IPDR-10).

Region search covers three levels: **country** and **Indian state** of the destination (GeoIP at query time,
``dst_country`` / ``dst_region``) and the **circle** of the subscriber's side, taken from the cell ID.

Circle convention (synthetic data): every cell ID starts with the two-letter circle code and a hyphen, e.g.
``DL-1001-10011``. Real operators do not encode the circle in the cell ID; they need a cell-site → circle
reference table (README §I L-56). Case workbooks load a ``cell_site`` table (DATA_FORMATS §9) used for locations;
deriving the circle from it is future work, so the prefix rule still applies to all data.
"""
from __future__ import annotations

# code → (circle name, states / union territories it covers). The 22 licensed service areas; names only.
CIRCLES: dict[str, tuple[str, str]] = {
    "AP": ("Andhra Pradesh", "Andhra Pradesh, Telangana"),
    "AS": ("Assam", "Assam"),
    "BR": ("Bihar", "Bihar, Jharkhand"),
    "DL": ("Delhi", "Delhi"),
    "GJ": ("Gujarat", "Gujarat"),
    "HP": ("Himachal Pradesh", "Himachal Pradesh"),
    "HR": ("Haryana", "Haryana"),
    "JK": ("Jammu & Kashmir", "Jammu and Kashmir, Ladakh"),
    "KA": ("Karnataka", "Karnataka"),
    "KL": ("Kerala", "Kerala, Lakshadweep"),
    "KO": ("Kolkata", "West Bengal (Kolkata)"),
    "MH": ("Maharashtra", "Maharashtra, Goa"),
    "MP": ("Madhya Pradesh", "Madhya Pradesh, Chhattisgarh"),
    "MU": ("Mumbai", "Maharashtra (Mumbai)"),
    "NE": ("North East", "Arunachal Pradesh, Manipur, Meghalaya, Mizoram, Nagaland, Tripura"),
    "OR": ("Odisha", "Odisha"),
    "PB": ("Punjab", "Punjab, Chandigarh"),
    "RJ": ("Rajasthan", "Rajasthan"),
    "TN": ("Tamil Nadu", "Tamil Nadu, Puducherry"),
    "UE": ("UP East", "Uttar Pradesh (East)"),
    "UW": ("UP West", "Uttar Pradesh (West), Uttarakhand"),
    "WB": ("West Bengal", "West Bengal, Andaman and Nicobar Islands, Sikkim"),
}


def circle_code(value: str | None) -> str | None:
    """Validated circle code (upper case) or None; raises ValueError for an unknown code."""
    v = (value or "").strip().upper()
    if not v:
        return None
    if v not in CIRCLES:
        raise ValueError(f"circle must be one of {sorted(CIRCLES)}")
    return v


def circle_of(cell_id: str | None) -> str | None:
    """Circle code from a cell ID with the synthetic ``XX-`` prefix, else None."""
    if cell_id and len(cell_id) > 3 and cell_id[2] == "-" and cell_id[:2] in CIRCLES:
        return cell_id[:2]
    return None
