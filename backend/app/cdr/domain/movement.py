"""Movement indicators for one identifier (D3-08, rules LA-01 / LA-02 / LA-03).

Pure functions over located events. Every threshold can be supplied by the analyst. A threshold the analyst leaves empty
takes a PROPOSED default (DEFAULTS below; DR-18 has no approved value, so the defaults are listed with each result and can
be changed in the environment). The result is an indicator for review, never proof. Positions are serving-tower sites, which are approximate; a tower is not the device's position.

* LA-01 impossible travel: two consecutive located events at different sites whose implied speed (distance / time)
  is above ``max_speed_kmh`` and whose distance is at least ``min_distance_km`` (short hops between neighbouring
  sites are common and are excluded by the analyst's minimum distance).
* LA-02 rapid tower change: two consecutive located events at different sites within ``rapid_change_window_seconds``.
* LA-03 possible cloning / concurrent use: two events of the same identifier at sites at least ``min_distance_km``
  apart within ``concurrent_window_seconds`` (including the same instant). Consecutive or not.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, replace
from datetime import datetime

from app.cdr.domain.geo import haversine_m

MAX_INSTANCES = 50

RULES = {
    "LA-01": "Impossible travel: implied speed between two consecutive located events is above the analyst's limit",
    "LA-02": "Rapid tower change: the serving site changes within the analyst's time window",
    "LA-03": "Possible cloning / concurrent use: the same identifier is seen at two distant sites at (nearly) the same time",
}
REQUIRES = {
    "LA-01": ("max_speed_kmh", "min_distance_km"),
    "LA-02": ("rapid_change_window_seconds",),
    "LA-03": ("concurrent_window_seconds", "min_distance_km"),
}
LIMITATIONS = [
    "Positions are the serving towers' approximate sites, not the device's position; sector coverage can be wide.",
    "A fast or simultaneous change can also come from a data error, a wrong tower location, a clock offset between "
    "systems, roaming or a second SIM / handset of the same subscriber. It is an indicator for analyst review, not proof.",
    "A limit left empty uses a proposed default (listed with the result), not an approved standard (DR-18). "
    "No severity or confidence is calculated.",
]

# Proposed defaults, used only for a threshold the analyst did not give. Override with the environment variables below.
#  - 900 km/h: above the average ground speed of a commercial flight, so only travel no passenger vehicle or flight explains.
#  - 50 km: ignores hops between neighbouring sites (tower changes while still, or on a short trip).
#  - 60 s: a serving-site change within a minute / two places at once within a minute.
DEFAULTS: dict[str, float | int] = {
    "max_speed_kmh": 900.0,
    "min_distance_km": 50.0,
    "rapid_change_window_seconds": 60,
    "concurrent_window_seconds": 60,
}
_ENV_NAMES = {name: "D3_MOVEMENT_" + name.upper() for name in DEFAULTS}


def default_values() -> dict[str, float | int]:
    """DEFAULTS, with any valid override from the environment (e.g. D3_MOVEMENT_MAX_SPEED_KMH=600)."""
    out = dict(DEFAULTS)
    for name, env in _ENV_NAMES.items():
        raw = os.environ.get(env, "").strip()
        if not raw:
            continue
        try:
            value = float(raw)
        except ValueError:
            continue
        if value <= 0 and name in ("max_speed_kmh", "rapid_change_window_seconds"):
            continue
        if value < 0:
            continue
        out[name] = value if isinstance(DEFAULTS[name], float) else int(value)
    return out


@dataclass(frozen=True)
class Event:
    record_id: str
    time: datetime
    site_key: str
    latitude: float
    longitude: float
    site_name: str | None = None


@dataclass(frozen=True)
class MovementParams:
    max_speed_kmh: float | None = None
    min_distance_km: float | None = None
    rapid_change_window_seconds: int | None = None
    concurrent_window_seconds: int | None = None

    def missing(self, rule: str) -> list[str]:
        return [name for name in REQUIRES[rule] if getattr(self, name) is None]

    def active_rules(self) -> list[str]:
        return [r for r in RULES if not self.missing(r)]

    def as_dict(self) -> dict:
        return {k: v for k, v in self.__dict__.items() if v is not None}

    def with_defaults(self) -> tuple["MovementParams", dict]:
        """The same parameters with a proposed default for every threshold left empty, and which defaults were used."""
        defaults = default_values()
        used = {name: value for name, value in defaults.items() if getattr(self, name) is None}
        return replace(self, **used), used


def distance_km(a: Event, b: Event) -> float:
    return haversine_m(a.latitude, a.longitude, b.latitude, b.longitude) / 1000.0


def _site(e: Event) -> dict:
    return {"site_name": e.site_name, "latitude": e.latitude, "longitude": e.longitude, "time": e.time.isoformat(),
            "record_id": e.record_id}


def _instance(a: Event, b: Event, km: float, seconds: float) -> dict:
    out = {
        "from": _site(a), "to": _site(b), "distance_km": round(km, 2), "delta_seconds": int(seconds),
        "record_ids": [a.record_id, b.record_id],
    }
    if seconds > 0:
        out["implied_speed_kmh"] = round(km / (seconds / 3600.0), 1)
    return out


def evaluate(events: list[Event], params: MovementParams) -> dict[str, dict]:
    """Instances per rule id for the rules whose thresholds were supplied. ``events`` are the LOCATED events of ONE
    identifier. Returns ``{rule: {"instances": [...], "count": n, "truncated": bool}}``."""
    ordered = sorted(events, key=lambda e: (e.time, e.record_id))
    consecutive = [(a, b) for a, b in zip(ordered, ordered[1:]) if a.site_key != b.site_key]
    out: dict[str, dict] = {}

    def add(rule: str, items: list[dict]) -> None:
        out[rule] = {"instances": items[:MAX_INSTANCES], "count": len(items), "truncated": len(items) > MAX_INSTANCES}

    if "LA-01" in params.active_rules():
        items = []
        for a, b in consecutive:
            seconds = (b.time - a.time).total_seconds()
            km = distance_km(a, b)
            if seconds > 0 and km >= params.min_distance_km and km / (seconds / 3600.0) > params.max_speed_kmh:
                items.append(_instance(a, b, km, seconds))
        add("LA-01", items)
    if "LA-02" in params.active_rules():
        items = []
        for a, b in consecutive:
            seconds = (b.time - a.time).total_seconds()
            if 0 < seconds <= params.rapid_change_window_seconds:
                items.append(_instance(a, b, distance_km(a, b), seconds))
        add("LA-02", items)
    if "LA-03" in params.active_rules():
        items = []
        for i, a in enumerate(ordered):
            for b in ordered[i + 1:]:
                seconds = (b.time - a.time).total_seconds()
                if seconds > params.concurrent_window_seconds:
                    break
                if a.site_key == b.site_key:
                    continue
                km = distance_km(a, b)
                if km >= params.min_distance_km:
                    items.append(_instance(a, b, km, seconds))
        add("LA-03", items)
    return out
