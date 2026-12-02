"""D2-08 – communication behaviour profile of one number.

Times are converted to the configured analysis timezone (Asia/Kathmandu by
default). "Day" is ``day_start_hour <= hour < night_start_hour``; every other
hour is "night". Both boundaries are configurable per request and via the
DAY_START_HOUR / NIGHT_START_HOUR environment variables.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import psycopg

from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MIN_RECORDS = 20
MIN_ACTIVE_DAYS = 3


def _period_start(d: date, period: str) -> date:
    return d - timedelta(days=d.weekday()) if period == "week" else d.replace(day=1)


def _next_period(d: date, period: str) -> date:
    if period == "week":
        return d + timedelta(days=7)
    return date(d.year + (d.month == 12), d.month % 12 + 1, 1)


def _pct(part: int, whole: int) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def behaviour(
    conn: psycopg.Connection,
    f: CdrFilters,
    focus: str,
    tz: ZoneInfo,
    day_start: int,
    night_start: int,
    period: str,
) -> dict[str, Any]:
    rows = repo.event_rows(conn, CdrFilters(**{**f.__dict__, "numbers_any": [focus]}))
    hourly = Counter()
    weekday = Counter()
    daily: dict[str, Counter] = defaultdict(Counter)
    call_types = Counter()
    directions = Counter()
    dn = {"day": [], "night": []}
    ww = {"weekday": [], "weekend": []}
    periods: dict[date, dict] = {}

    for r in rows:
        ts = r["event_timestamp"].astimezone(tz)
        if r["direction"] == "UNKNOWN":
            rel = "unknown"
        elif r["originator"] == focus:
            rel = "outgoing"
        else:
            rel = "incoming"
        hourly[ts.hour] += 1
        weekday[ts.weekday()] += 1
        d = ts.date()
        daily[d.isoformat()]["total"] += 1
        daily[d.isoformat()][rel] += 1
        call_types[r["call_type"] or "(missing)"] += 1
        directions[rel] += 1
        (dn["day"] if day_start <= ts.hour < night_start else dn["night"]).append(r["record_id"])
        (ww["weekend"] if ts.weekday() >= 5 else ww["weekday"]).append(r["record_id"])
        p = _period_start(d, period)
        bucket = periods.setdefault(p, {"total": 0, "incoming": 0, "outgoing": 0, "unknown": 0,
                                        "contacts": set(), "duration_seconds": 0})
        bucket["total"] += 1
        bucket[rel] += 1
        contact = r["b_party_canonical"] if r["a_party_canonical"] == focus else r["a_party_canonical"]
        if contact is not None:  # a party without a canonical number is not a known contact
            bucket["contacts"].add(contact)
        bucket["duration_seconds"] += r["duration_seconds"] or 0

    total = len(rows)
    # ---- period comparison (gaps filled with zero periods) -------------
    comparison = []
    if periods:
        p, last = min(periods), max(periods)
        prev = None
        while p <= last:
            b = periods.get(p, {"total": 0, "incoming": 0, "outgoing": 0, "unknown": 0,
                                "contacts": set(), "duration_seconds": 0})
            item = {
                "period_start": p.isoformat(), "total": b["total"], "incoming": b["incoming"],
                "outgoing": b["outgoing"], "unknown_direction": b["unknown"],
                "unique_contacts": len(b["contacts"]), "duration_seconds": b["duration_seconds"],
                "change_from_previous": None, "change_pct": None,
            }
            if prev is not None:
                item["change_from_previous"] = b["total"] - prev
                item["change_pct"] = round(100 * (b["total"] - prev) / prev, 1) if prev else None
            comparison.append(item)
            prev = b["total"]
            p = _next_period(p, period)
    changes = [
        c for c in comparison
        if c["change_from_previous"] is not None
        and max(c["total"], c["total"] - c["change_from_previous"]) >= 5
        and (c["change_pct"] is None or abs(c["change_pct"]) >= 50)
    ]

    active_days = len(daily)
    sufficient = total >= MIN_RECORDS and active_days >= MIN_ACTIVE_DAYS
    findings = []
    if total:
        night_share = _pct(len(dn["night"]), total)
        findings.append({
            "finding": f"{night_share}% of records ({len(dn['night'])} of {total}) occurred at night "
                       f"({night_start:02d}:00–{day_start:02d}:00 local time).",
            "supporting_record_count": len(dn["night"]),
        })
        top_hour, top_count = max(hourly.items(), key=lambda kv: (kv[1], -kv[0]))
        findings.append({
            "finding": f"Most active hour: {top_hour:02d}:00–{top_hour:02d}:59 with {top_count} record(s).",
            "supporting_record_count": top_count,
        })
        findings.append({
            "finding": f"{directions['outgoing']} outgoing, {directions['incoming']} incoming and "
                       f"{directions['unknown']} direction-unknown record(s).",
            "supporting_record_count": total,
        })
        for c in changes[:5]:
            pct = "from zero" if c["change_pct"] is None else f"{c['change_pct']:+}%"
            findings.append({
                "finding": f"Activity in the {period} starting {c['period_start']} changed {pct} "
                           f"({c['total'] - c['change_from_previous']} → {c['total']} records).",
                "supporting_record_count": c["total"],
            })

    return {
        "day_night_definition": {
            "timezone": str(tz), "day_start_hour": day_start, "night_start_hour": night_start,
            "description": f"Day = {day_start:02d}:00–{night_start:02d}:00, night = {night_start:02d}:00–{day_start:02d}:00 (local time).",
        },
        "totals": {
            "total_records": total, "active_days": active_days,
            "unique_contacts": len({c for b in periods.values() for c in b["contacts"]}),
            "first_record_at": rows[0]["event_timestamp"] if rows else None,
            "last_record_at": rows[-1]["event_timestamp"] if rows else None,
        },
        "day_vs_night": {
            "day": len(dn["day"]), "night": len(dn["night"]),
            "day_pct": _pct(len(dn["day"]), total), "night_pct": _pct(len(dn["night"]), total),
            "night_record_ids": dn["night"][:1000],
        },
        "weekday_vs_weekend": {
            "weekday": len(ww["weekday"]), "weekend": len(ww["weekend"]),
            "weekday_pct": _pct(len(ww["weekday"]), total), "weekend_pct": _pct(len(ww["weekend"]), total),
            "weekend_record_ids": ww["weekend"][:1000],
        },
        "hourly": [
            {"hour": h, "label": f"{h:02d}:00", "total": hourly.get(h, 0),
             "period": "day" if day_start <= h < night_start else "night"}
            for h in range(24)
        ],
        "weekday_distribution": [{"weekday": WEEKDAYS[i], "total": weekday.get(i, 0)} for i in range(7)],
        "call_type_distribution": [{"call_type": k, "total": v} for k, v in call_types.most_common()],
        "direction_distribution": {k: directions.get(k, 0) for k in ("incoming", "outgoing", "unknown")},
        "daily": [
            {"date": d, "total": c["total"], "incoming": c["incoming"], "outgoing": c["outgoing"],
             "unknown_direction": c["unknown"]}
            for d, c in sorted(daily.items())
        ],
        "period": period,
        "period_comparison": comparison,
        "frequency_changes": changes,
        "findings": findings,
        "data_sufficiency": {
            "sufficient": sufficient,
            "minimum_records": MIN_RECORDS,
            "minimum_active_days": MIN_ACTIVE_DAYS,
            "message": (
                "Enough data for a behaviour profile." if sufficient else
                f"Insufficient data for reliable behaviour patterns ({total} records over {active_days} "
                f"active day(s); at least {MIN_RECORDS} records over {MIN_ACTIVE_DAYS} days recommended). "
                "Figures below are descriptive only."
            ),
        },
    }
