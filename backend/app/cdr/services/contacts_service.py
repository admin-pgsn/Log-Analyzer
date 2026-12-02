"""D2-07 – top contacts and common contacts."""

from __future__ import annotations

from typing import Any

import psycopg

from app.cdr.repositories import analytics_repository as arepo
from app.cdr.repositories.cdr_repository import CdrFilters


def _shape(row: dict) -> dict:
    row = dict(row)
    row["record_count"] = row["total_count"]
    row["raw_values"] = sorted(v for v in row["raw_values"] if v is not None)
    return row


def top_contacts(conn: psycopg.Connection, f: CdrFilters, focus: str | None, limit: int, max_ids: int) -> dict[str, Any]:
    if focus:
        rows = arepo.top_contacts_of(conn, f, focus, limit, max_ids)
        mode = "contacts_of_number"
    else:
        rows = arepo.most_active_numbers(conn, f, limit, max_ids)
        mode = "most_active_numbers"
    return {"mode": mode, "contacts": [_shape(r) for r in rows]}


def common_contacts(
    conn: psycopg.Connection, f: CdrFilters, subscribers: list[str], min_shared: int, max_ids: int
) -> dict[str, Any]:
    rows = arepo.contacts_for_subscribers(conn, f, subscribers, max_ids)
    selected = set(subscribers)
    by_contact: dict[str, dict[str, dict]] = {}
    totals = {s: 0 for s in subscribers}
    direct: list[dict] = []
    for r in rows:
        totals[r["subscriber"]] += r["count"]
        stats = {k: r[k] for k in (
            "count", "incoming", "outgoing", "unknown_direction", "total_duration_seconds",
            "first_observed", "last_observed", "record_ids",
        )}
        if r["contact"] in selected:
            if r["subscriber"] < r["contact"]:
                direct.append({"numbers": [r["subscriber"], r["contact"]], **stats})
            continue
        by_contact.setdefault(r["contact"], {})[r["subscriber"]] = stats

    common = []
    for contact, per in by_contact.items():
        if len(per) < min_shared:
            continue
        common.append({
            "contact_number": contact,
            "shared_by": len(per),
            "total_count": sum(s["count"] for s in per.values()),
            "per_subscriber": {s: per.get(s) for s in subscribers},
        })
    common.sort(key=lambda c: (-c["shared_by"], -c["total_count"], c["contact_number"]))
    notes = [
        "A common contact means each listed subscriber has CDR records with that number in this case; "
        "it does not imply the subscribers know each other.",
    ]
    missing = [s for s, n in totals.items() if n == 0]
    if missing:
        notes.append(f"No records found for: {', '.join(missing)}.")
    return {
        "common_contacts": common,
        "direct_links_between_selected": direct,
        "subscriber_totals": totals,
        "notes": notes,
    }
