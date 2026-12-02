"""Country profile for tower validation (Phase 2D): India (current) and Nepal (legacy).

A profile decides only what is CHECKED on a tower row (coordinate bounding box, allowed MCC
values, which administrative columns are expected). It never changes how a cell is matched:
matching stays exact on the normalised logical key (generation, MCC, MNC, LAC/TAC, cell identity)
- a CDR cell that has no exact tower row stays unresolved under every profile.

Selection: environment variable ``D3_TOWER_PROFILE`` = ``india`` | ``nepal``. The CODE default is
``nepal`` so that existing Nepal fixtures and regression runs behave exactly as before; the
isolated India stack (S6-B scripts, ``dev_only`` generators) sets ``india`` explicitly. An
unknown value fails closed (ValueError) instead of silently falling back.

The India bounding box is a coarse rectangle around the Indian mainland and island territories
(PROPOSED, like the Nepal one, decision D-14): it is a plausibility check, not a border.
Coordinates outside it are a WARNING on import and an error on query points. No real tower
coordinates or base-map data are contained here.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass

ENV_TOWER_PROFILE = "D3_TOWER_PROFILE"
DEFAULT_PROFILE = "nepal"  # code default; the isolated India stack selects "india" explicitly

# India: MCC 404 and 405 (ITU-T E.212). Nepal: 429.
INDIA_MCCS = frozenset({"404", "405"})
NEPAL_MCCS = frozenset({"429"})
# India PIN code: 6 digits, first digit 1-9 (never 0). Format check only - no PIN lookup.
PINCODE_PATTERN = re.compile(r"[1-9][0-9]{5}")


@dataclass(frozen=True)
class TowerProfile:
    code: str  # "india" | "nepal"
    country_iso: str
    lat_range: tuple[float, float]
    lon_range: tuple[float, float]
    mccs: frozenset[str]
    bbox_warning_code: str
    bbox_warning_message: str
    map_centre: tuple[float, float]  # display hint only (lat, lon)

    def in_bbox(self, lat: float, lon: float) -> bool:
        return (
            self.lat_range[0] <= lat <= self.lat_range[1]
            and self.lon_range[0] <= lon <= self.lon_range[1]
        )

    def mcc_allowed(self, mcc: str) -> bool:
        return mcc in self.mccs


NEPAL = TowerProfile(
    code="nepal",
    country_iso="NP",
    lat_range=(26.3, 30.5),  # PROPOSED (D-14)
    lon_range=(80.0, 88.3),  # PROPOSED (D-14)
    mccs=NEPAL_MCCS,
    bbox_warning_code="outside_nepal_bbox",
    bbox_warning_message="Coordinates lie outside the PROPOSED Nepal bounding box.",
    map_centre=(28.3, 84.1),
)

INDIA = TowerProfile(
    code="india",
    country_iso="IN",
    lat_range=(6.0, 37.5),  # PROPOSED: mainland + islands (Andaman & Nicobar south to ~6.7)
    lon_range=(68.0, 97.5),  # PROPOSED
    mccs=INDIA_MCCS,
    bbox_warning_code="outside_india_bbox",
    bbox_warning_message="Coordinates lie outside the PROPOSED India bounding box.",
    map_centre=(22.5, 79.0),
)

PROFILES: dict[str, TowerProfile] = {NEPAL.code: NEPAL, INDIA.code: INDIA}


_CONFIGURED_DEFAULT: str | None = None


def configure_default_profile(code: str | None) -> None:
    """The profile used when none is named and `D3_TOWER_PROFILE` is not set: given by the host application (the main application's
    own settings), so the shared process's environment does not have to carry it. `None` removes it."""
    global _CONFIGURED_DEFAULT
    _CONFIGURED_DEFAULT = code


def get_profile(code: str | None = None) -> TowerProfile:
    """Profile for ``code``; ``None`` reads ``D3_TOWER_PROFILE``, then the host's default (default ``nepal``).

    Read on every call so a test or a regression run can switch profile without a reload.
    """
    chosen = (code if code is not None else os.environ.get(ENV_TOWER_PROFILE, "") or (_CONFIGURED_DEFAULT or "")).strip().lower()
    chosen = chosen or DEFAULT_PROFILE
    try:
        return PROFILES[chosen]
    except KeyError:
        raise ValueError("unknown tower profile") from None
