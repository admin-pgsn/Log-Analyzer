"""D2-06 – frequency and duration analysis."""

from __future__ import annotations

from typing import Any

import psycopg

from app.cdr.repositories import analytics_repository as arepo
from app.cdr.repositories.cdr_repository import CdrFilters

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def _num(v):
    return float(v) if v is not None else None


def frequency(conn: psycopg.Connection, f: CdrFilters, focus: str | None, tz: str) -> dict[str, Any]:
    data = arepo.frequency(conn, f, focus, tz)
    t = data["totals"]
    totals = {k: t[k] for k in (
        "total_records", "incoming_calls", "outgoing_calls", "calls_unknown_direction",
        "incoming_sms", "outgoing_sms", "sms_unknown_direction", "data_records",
        "unclassified_records", "incoming_total", "outgoing_total", "call_records",
        "first_record_at", "last_record_at",
    )}
    duration = {
        "basis": "Voice-call records with a recorded duration. Missing durations are excluded, not treated as zero.",
        "total_call_duration_seconds": int(t["total_call_duration_seconds"] or 0),
        "average_call_duration_seconds": _num(t["average_call_duration_seconds"]),
        "median_call_duration_seconds": _num(t["median_call_duration_seconds"]),
        "max_call_duration_seconds": t["max_call_duration_seconds"],
        "min_call_duration_seconds": t["min_call_duration_seconds"],
        "calls_with_duration": t["calls_with_duration"],
        "calls_missing_duration": t["calls_missing_duration"],
        "records_missing_duration": t["records_missing_duration"],
    }
    hourly_map = {r["hour"]: r["total"] for r in data["hourly"]}
    hourly = [{"hour": h, "label": f"{h:02d}:00", "total": hourly_map.get(h, 0)} for h in range(24)]
    weekday_map = {r["isodow"]: r["total"] for r in data["weekday"]}
    weekday = [{"weekday": WEEKDAYS[i - 1], "total": weekday_map.get(i, 0)} for i in range(1, 8)]

    def peak(items, key, label):
        items = [i for i in items if i["total"] > 0]
        if not items:
            return None
        top = max(i["total"] for i in items)
        return {"values": [i[key] for i in items if i["total"] == top], "count": top, "label": label}

    peaks = {
        "peak_hours": peak(hourly, "label", "Hour of day (local time) with the most records"),
        "peak_days": peak(data["daily"], "period", "Calendar day with the most records"),
        "peak_weekdays": peak(weekday, "weekday", "Day of week with the most records"),
        "weekday_distribution": weekday,
    }
    notes = []
    if t["total_records"] == 0:
        notes.append("No records match the selected filters.")
    if focus:
        notes.append("Incoming/outgoing are relative to the selected number.")
    else:
        notes.append("Incoming/outgoing are relative to each record's a-party (served subscriber).")
    if t["sms_unknown_direction"]:
        notes.append(f"{t['sms_unknown_direction']} SMS record(s) have no direction in the source call_type.")
    if t["calls_missing_duration"]:
        notes.append(f"{t['calls_missing_duration']} call record(s) have no duration and are excluded from duration statistics.")
    return {
        "totals": totals, "duration": duration, "daily": data["daily"], "weekly": data["weekly"],
        "monthly": data["monthly"], "hourly": hourly, "peaks": peaks, "notes": notes,
    }
