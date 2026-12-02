"""Shared request dependencies for the Developer 2 routers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime

from fastapi import Query

from app.cdr.core.analytics_config import get_settings
from app.cdr.utils.timeutil import to_range


@dataclass(frozen=True)
class Window:
    start: datetime | None
    end: datetime | None

    def as_dict(self) -> dict:
        return {"start": self.start, "end": self.end, "timezone": get_settings().timezone_name}


def time_window(
    start_date: date | None = Query(None, description="Inclusive start date (in the display timezone, see GET /api/profile)"),
    end_date: date | None = Query(None, description="Inclusive end date (in the display timezone, see GET /api/profile)"),
    start_time: datetime | None = Query(
        None, description="Precise start, ISO 8601 WITH offset (naive values are rejected). Overrides start_date."),
    end_time: datetime | None = Query(
        None, description="Precise exclusive end, ISO 8601 WITH offset (naive values are rejected). Overrides end_date."),
) -> Window:
    start, end = to_range(start_date, end_date, start_time, end_time)
    return Window(start, end)


def parse_number_list(raw: list[str] | None) -> list[str]:
    """Accept repeated ``?numbers=a&numbers=b`` and/or comma-separated values."""
    out: list[str] = []
    for item in raw or []:
        out.extend(p.strip() for p in item.split(",") if p.strip())
    return out
