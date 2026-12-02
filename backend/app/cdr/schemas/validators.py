"""Shared, strict input types for future D3 endpoints (Step 7, plan Stage 7.7).

Values marked PROPOSED are D3 proposals for team review (decision D-14) and are kept as
settings or constants so they can be changed without code changes:

* country bounding box of the ACTIVE tower profile (``app.cdr.domain.country_profile``, PROPOSED).
  Nepal (code default): latitude 26.3 .. 30.5, longitude 80.0 .. 88.3; India: 6.0 .. 37.5 /
  68.0 .. 97.5. Points outside it are rejected in queries (border towers may need a margin -
  D-14);
* maximum query time range (``D3_MAX_QUERY_RANGE_DAYS``, PROPOSED default 366 days);
* maximum search radius (PROPOSED 50 km); page size (``D3_MAX_PAGE_SIZE``, default 500).

Identifier types reuse the canonicalisation of ``app.cdr.security.pseudonymisation`` (formatting
removed, ASCII digits only, so Nepali/Devanagari digits and Unicode look-alikes are
rejected). Error messages never contain the submitted value.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Annotated

from pydantic import AfterValidator, Field, model_validator

from app.cdr.domain.country_profile import NEPAL, get_profile
from app.cdr.schemas.base import StrictRequest
from app.cdr.security.context import CASE_ID_PATTERN
from app.cdr.security.pseudonymisation import IdentifierType, InvalidIdentifier, canonicalize

NEPAL_LAT_RANGE = NEPAL.lat_range  # PROPOSED (D-14); kept for existing imports
NEPAL_LON_RANGE = NEPAL.lon_range  # PROPOSED (D-14)
MAX_RADIUS_METERS = 50_000  # PROPOSED
DEFAULT_MAX_RANGE_DAYS = 366  # PROPOSED (D3_MAX_QUERY_RANGE_DAYS)
DEFAULT_MAX_PAGE_SIZE = 500


def _identifier(kind: IdentifierType):
    def check(value: str) -> str:
        try:
            canonical = canonicalize(kind, value)
        except InvalidIdentifier as exc:
            raise ValueError(str(exc)) from None
        if kind is IdentifierType.IMEI and len(canonical) == 15 and not luhn_ok(canonical):
            raise ValueError("imei check digit is invalid")
        return canonical

    return AfterValidator(check)


def luhn_ok(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        number = int(char)
        if index % 2 == 1:
            number *= 2
            if number > 9:
                number -= 9
        total += number
    return total % 10 == 0


def _case_id(value: str) -> str:
    if not CASE_ID_PATTERN.fullmatch(value):
        raise ValueError("case id has an invalid format")
    return value


Msisdn = Annotated[str, Field(max_length=32), _identifier(IdentifierType.MSISDN)]
Imei = Annotated[str, Field(max_length=32), _identifier(IdentifierType.IMEI)]
Imsi = Annotated[str, Field(max_length=32), _identifier(IdentifierType.IMSI)]
CaseId = Annotated[str, Field(max_length=64), AfterValidator(_case_id)]
def _in_range(axis: str):
    """Range check against the ACTIVE tower profile (Phase 2D), read at call time."""

    def check(value: float) -> float:
        low, high = getattr(get_profile(), axis)
        if not low <= value <= high:
            raise ValueError(f"value must be within {low} .. {high}")
        return value

    return AfterValidator(check)


# Bounds follow the active profile (D3_TOWER_PROFILE; code default nepal = unchanged).
Latitude = Annotated[float, Field(allow_inf_nan=False), _in_range("lat_range")]
Longitude = Annotated[float, Field(allow_inf_nan=False), _in_range("lon_range")]
RadiusMeters = Annotated[int, Field(ge=1, le=MAX_RADIUS_METERS)]
PageLimit = Annotated[int, Field(ge=1, le=DEFAULT_MAX_PAGE_SIZE)]


class GeoPoint(StrictRequest):
    lat: Latitude
    lon: Longitude


class TimeRange(StrictRequest):
    """Timezone-aware, ordered, and at most DEFAULT_MAX_RANGE_DAYS long."""

    start: datetime
    end: datetime

    @model_validator(mode="after")
    def _check(self) -> TimeRange:
        check_time_range(self.start, self.end, max_days=DEFAULT_MAX_RANGE_DAYS)
        return self


def check_time_range(start: datetime, end: datetime, *, max_days: int) -> None:
    if start.utcoffset() is None or end.utcoffset() is None:
        raise ValueError("times must include a timezone")
    if end <= start:
        raise ValueError("end must be after start")
    if end - start > timedelta(days=max_days):
        raise ValueError(f"time range must not exceed {max_days} days")
