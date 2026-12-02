"""Time-range helpers (IB-3, OPEN-06).

Stored ``event_timestamp`` values are UTC instants and are authoritative. Precise filters
(``start_time`` / ``end_time``) must carry an explicit UTC offset: a naive value is
rejected, never re-interpreted. Date-only filters are inclusive whole days in the display
timezone (default Asia/Kathmandu)."""

from datetime import date, datetime, time, timedelta

from app.cdr.core.analytics_config import get_settings


def to_range(
    start_date: date | None,
    end_date: date | None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> tuple[datetime | None, datetime | None]:
    """Return a half-open [start, end) range of timezone-aware datetimes."""
    tz = get_settings().tz
    start = end = None
    if start_time is not None:
        start = require_aware(start_time, "start_time")
    elif start_date is not None:
        start = datetime.combine(start_date, time.min, tzinfo=tz)
    if end_time is not None:
        end = require_aware(end_time, "end_time")
    elif end_date is not None:
        end = datetime.combine(end_date + timedelta(days=1), time.min, tzinfo=tz)
    if start and end and start >= end:
        raise ValueError("The start of the time range must be before its end.")
    return start, end


def require_aware(value: datetime, label: str) -> datetime:
    """Reject timestamps without an explicit UTC offset (never guessed or re-interpreted)."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError(f"{label} must include an explicit UTC offset (e.g. 2026-10-01T09:00:00+05:45).")
    return value


def local(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    return dt.astimezone(get_settings().tz)
