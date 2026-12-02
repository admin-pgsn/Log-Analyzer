"""D2-02 – Geographic filter integration with Developer 3.

Developer 3 owns tower master data and geographic analysis. This module does
NOT resolve locations itself; it only defines how Developer 2's search consumes
Developer 3's geographic search API:

    GET {GEO_API_BASE_URL}/api/geo/cells/search
        ?case_id=..&lat=..&lon=..&radius_m=..        (circle search)
        ?case_id=..&area_id=..                      (named area / polygon)
    200 -> {"cell_ids": ["TWR001", ...], "source": "...", "as_of": "..."}

The returned cell ids are applied as ``tower_id = ANY(cell_ids)`` to the
case-scoped CDR query. When ``GEO_API_BASE_URL`` is not configured, the
provider reports itself unavailable and geographic filters are rejected with
HTTP 503 – no location result is ever fabricated.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

import httpx

from app.cdr.core.analytics_config import get_settings


class GeoUnavailableError(RuntimeError):
    pass


@dataclass(frozen=True)
class GeoQuery:
    lat: float | None = None
    lon: float | None = None
    radius_m: float | None = None
    area_id: str | None = None

    def is_empty(self) -> bool:
        return self.area_id is None and self.lat is None and self.lon is None

    def as_params(self) -> dict:
        if self.area_id:
            return {"area_id": self.area_id}
        if self.lat is None or self.lon is None or self.radius_m is None:
            raise ValueError("geo_lat, geo_lon and geo_radius_m must be supplied together.")
        if not (-90 <= self.lat <= 90 and -180 <= self.lon <= 180 and 0 < self.radius_m <= 100_000):
            raise ValueError("Invalid geographic filter values.")
        return {"lat": self.lat, "lon": self.lon, "radius_m": self.radius_m}


class GeoSearchProvider(Protocol):
    name: str

    def status(self) -> tuple[bool, str | None]: ...

    def resolve_cell_ids(self, case_id: str, query: GeoQuery) -> list[str]: ...


class UnavailableGeoProvider:
    name = "unavailable"
    reason = (
        "Geographic filtering is not available: Developer 3's geographic search API "
        "is not configured (set GEO_API_BASE_URL)."
    )

    def status(self) -> tuple[bool, str | None]:
        return False, self.reason

    def resolve_cell_ids(self, case_id: str, query: GeoQuery) -> list[str]:
        raise GeoUnavailableError(self.reason)


class HttpGeoProvider:
    name = "developer3-http"

    def __init__(self, base_url: str, timeout: float) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def status(self) -> tuple[bool, str | None]:
        return True, None

    def resolve_cell_ids(self, case_id: str, query: GeoQuery) -> list[str]:
        params = {"case_id": case_id, **query.as_params()}
        try:
            resp = httpx.get(f"{self.base_url}/api/geo/cells/search", params=params, timeout=self.timeout)
            resp.raise_for_status()
            payload = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise GeoUnavailableError(f"Developer 3 geographic API call failed: {exc.__class__.__name__}") from exc
        cell_ids = payload.get("cell_ids")
        if not isinstance(cell_ids, list) or not all(isinstance(c, str) for c in cell_ids):
            raise GeoUnavailableError("Developer 3 geographic API returned an unexpected response.")
        return cell_ids


def get_geo_provider() -> GeoSearchProvider:
    s = get_settings()
    if s.geo_api_base_url:
        return HttpGeoProvider(s.geo_api_base_url, s.geo_api_timeout_seconds)
    return UnavailableGeoProvider()


EXPECTED_CONTRACT = {
    "method": "GET",
    "path": "/api/geo/cells/search",
    "query": {"case_id": "str", "lat": "float", "lon": "float", "radius_m": "float", "area_id": "str (alternative)"},
    "response": {"cell_ids": ["str"], "source": "str", "as_of": "datetime"},
}
