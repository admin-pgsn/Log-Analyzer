"""Multi-number and multi-IMEI merge analysis (Requirement 10).

An analyst names the numbers, IMEIs and IMSIs that may belong to ONE subject (one person using several SIMs and
handsets). The records of the SERVED subscriber side that match ANY of them are merged and analysed together:

* which number was used with which IMEI / IMSI, and when (the cross-use matrix);
* the order in which handsets and SIMs were used, and the switches between them;
* the combined activity, the contacts the subject's numbers share, the communication between the subject's own
  numbers, and the towers used;
* suggestions: numbers, IMEIs and IMSIs that are NOT in the group but were recorded together with it.

Everything is an observation from the records. A shared IMEI or IMSI shows that identifiers were recorded together;
it does not prove that one person used them. Nothing here changes a record or creates a person.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

import psycopg

from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters
from app.cdr.utils.msisdn import require_canonical

MAX_IDENTIFIERS = 50
MAX_IDS = 20
MAX_SWITCHES = 200
TOP = 20

CAVEAT = (
    "Identifiers are grouped because the ANALYST put them in the group or because they were recorded together. A shared "
    "IMEI or IMSI is an observed association, not proof that the same person used them. Records are those of the served "
    "subscriber side (the a-party, its handset and SIM)."
)


class InvalidGroup(ValueError):
    """The group has no identifiers or too many (HTTP 422)."""


def _clean(values: list[str] | None) -> list[str]:
    out: list[str] = []
    for v in values or []:
        for part in str(v).split(","):
            part = part.strip()
            if part and part not in out:
                out.append(part)
    return out


def normalise_group(numbers: list[str] | None, imeis: list[str] | None, imsis: list[str] | None) -> dict[str, list[str]]:
    nums = []
    for n in _clean(numbers):
        c = require_canonical(n, f"The number {n}")  # a non-canonical number is refused, never guessed
        if c not in nums:
            nums.append(c)
    group = {"numbers": nums, "imeis": _clean(imeis), "imsis": _clean(imsis)}
    total = sum(len(v) for v in group.values())
    if total == 0:
        raise InvalidGroup("Give at least one number, IMEI or IMSI.")
    if total > MAX_IDENTIFIERS:
        raise InvalidGroup(f"A group is limited to {MAX_IDENTIFIERS} identifiers.")
    return group


def _span(rows: list[dict]) -> tuple[Any, Any]:
    times = [r["event_timestamp"] for r in rows]
    return (min(times), max(times)) if times else (None, None)


def _ids(rows: list[dict]) -> list[str]:
    return [r["record_id"] for r in rows[:MAX_IDS]]


def analyse_merge(conn: psycopg.Connection, f: CdrFilters, group: dict[str, list[str]], tz) -> dict[str, Any]:
    nums, imeis, imsis = set(group["numbers"]), set(group["imeis"]), set(group["imsis"])
    scoped = CdrFilters(**{**f.__dict__, "own_any": (group["numbers"], group["imeis"], group["imsis"])})
    rows = repo.event_rows(conn, scoped)
    notes = [CAVEAT]
    if not rows:
        notes.insert(0, "No served-subscriber records of this case match the group in the selected period.")

    # ---- identifiers observed (group members and what was recorded together with them)
    by_number: dict[str, list[dict]] = defaultdict(list)
    by_imei: dict[str, list[dict]] = defaultdict(list)
    by_imsi: dict[str, list[dict]] = defaultdict(list)
    pairs: dict[tuple[str | None, str | None, str | None], list[dict]] = defaultdict(list)
    for r in rows:
        number = r["a_party_canonical"]
        imei = (r["imei"] or "").strip() or None
        imsi = (r["imsi"] or "").strip() or None
        if number:
            by_number[number].append(r)
        if imei:
            by_imei[imei].append(r)
        if imsi:
            by_imsi[imsi].append(r)
        pairs[(number, imei, imsi)].append(r)

    def ident(kind: str, value: str, members: set[str], source: dict[str, list[dict]]) -> dict:
        rs = source.get(value, [])
        first, last = _span(rs)
        return {"type": kind, "value": value, "in_group": value in members, "record_count": len(rs),
                "first_observed": first, "last_observed": last, "supporting_record_ids": _ids(rs)}

    identifiers = (
        [ident("number", v, nums, by_number) for v in sorted(set(by_number) | nums)]
        + [ident("imei", v, imeis, by_imei) for v in sorted(set(by_imei) | imeis)]
        + [ident("imsi", v, imsis, by_imsi) for v in sorted(set(by_imsi) | imsis)]
    )
    not_observed = [i["value"] for i in identifiers if i["in_group"] and i["record_count"] == 0]
    if not_observed:
        notes.append("Not observed as the served subscriber in this period: " + ", ".join(not_observed) + ".")

    cross_use = []
    for (number, imei, imsi), rs in pairs.items():
        first, last = _span(rs)
        cross_use.append({"number": number, "imei": imei, "imsi": imsi, "record_count": len(rs), "first_observed": first,
                          "last_observed": last, "supporting_record_ids": _ids(rs)})
    cross_use.sort(key=lambda x: (x["first_observed"], str(x["number"]), str(x["imei"])))

    # ---- suggestions: recorded together with the group but not in it
    suggestions = []
    for i in identifiers:
        if i["in_group"] or i["record_count"] == 0:
            continue
        if i["type"] == "number":
            via = sorted({v for r in by_number[i["value"]] for v in ((r["imei"] or "").strip(), (r["imsi"] or "").strip())
                          if v in imeis | imsis})
        elif i["type"] == "imei":
            via = sorted({r["a_party_canonical"] for r in by_imei[i["value"]] if r["a_party_canonical"] in nums})
        else:
            via = sorted({r["a_party_canonical"] for r in by_imsi[i["value"]] if r["a_party_canonical"] in nums})
        suggestions.append({**i, "recorded_together_with": via})
    suggestions.sort(key=lambda s: (-s["record_count"], s["type"], s["value"]))

    # ---- order of use and switches between handsets / SIMs
    switches = []
    prev = None
    for r in rows:
        key = (r["a_party_canonical"], (r["imei"] or "").strip() or None, (r["imsi"] or "").strip() or None)
        if prev is not None and key != prev[0]:
            switches.append({
                "at": r["event_timestamp"],
                "from": {"number": prev[0][0], "imei": prev[0][1], "imsi": prev[0][2]},
                "to": {"number": key[0], "imei": key[1], "imsi": key[2]},
                "changed": [n for n, a, b in zip(("number", "imei", "imsi"), prev[0], key) if a != b],
                "record_ids": [prev[1], r["record_id"]],
            })
        prev = (key, r["record_id"])

    # ---- combined activity
    totals = {
        "records": len(rows),
        "calls": sum(1 for r in rows if r["comm_category"] == "CALL"),
        "sms": sum(1 for r in rows if r["comm_category"] == "SMS"),
        "data": sum(1 for r in rows if r["comm_category"] == "DATA"),
        "total_duration_seconds": sum(r["duration_seconds"] or 0 for r in rows if r["comm_category"] == "CALL"),
        "numbers": len(by_number), "imeis": len(by_imei), "imsis": len(by_imsi),
        "first_record_at": rows[0]["event_timestamp"] if rows else None,
        "last_record_at": rows[-1]["event_timestamp"] if rows else None,
    }
    daily: dict[str, Counter] = defaultdict(Counter)
    for r in rows:
        d = r["event_timestamp"].astimezone(tz).date().isoformat()
        daily[d]["total"] += 1
        daily[d][r["a_party_canonical"] or "(no canonical number)"] += 1
    daily_series = [{"date": d, "total": c["total"], "by_number": {k: v for k, v in c.items() if k != "total"}}
                    for d, c in sorted(daily.items())]
    totals["active_days"] = len(daily_series)

    # ---- contacts of the group and communication inside it
    contacts: dict[str, dict] = {}
    internal: dict[tuple[str, str], list[dict]] = defaultdict(list)
    for r in rows:
        a, b = r["a_party_canonical"], r["b_party_canonical"]
        if a in nums and b in nums and a != b:
            internal[tuple(sorted((a, b)))].append(r)
        if b is None or b in nums:
            continue
        c = contacts.setdefault(b, {"contact_number": b, "total_count": 0, "per_number": Counter(), "rows": []})
        c["total_count"] += 1
        c["per_number"][a or "(no canonical number)"] += 1
        c["rows"].append(r)
    contact_list = []
    for c in sorted(contacts.values(), key=lambda x: (-x["total_count"], x["contact_number"]))[:TOP]:
        first, last = _span(c["rows"])
        contact_list.append({"contact_number": c["contact_number"], "total_count": c["total_count"],
                             "shared_by_numbers": len(c["per_number"]), "per_number": dict(c["per_number"]),
                             "first_observed": first, "last_observed": last, "supporting_record_ids": _ids(c["rows"])})
    contact_list.sort(key=lambda x: (-x["shared_by_numbers"], -x["total_count"], x["contact_number"]))
    internal_list = []
    for (a, b), rs in sorted(internal.items()):
        first, last = _span(rs)
        internal_list.append({"numbers": [a, b], "record_count": len(rs), "first_observed": first, "last_observed": last,
                              "supporting_record_ids": _ids(rs)})

    # ---- towers
    towers: dict[tuple[str | None, str | None], list[dict]] = defaultdict(list)
    for r in rows:
        if r["tower_id"]:
            towers[(r["tower_id"], r["lac"])].append(r)
    tower_list = []
    for (tower, lac), rs in sorted(towers.items(), key=lambda kv: (-len(kv[1]), str(kv[0])))[:TOP]:
        first, last = _span(rs)
        tower_list.append({"tower_id": tower, "lac": lac, "record_count": len(rs),
                           "numbers": sorted({r["a_party_canonical"] for r in rs if r["a_party_canonical"]}),
                           "first_observed": first, "last_observed": last, "supporting_record_ids": _ids(rs)})

    return {
        "group": group, "totals": totals, "identifiers": identifiers, "cross_use": cross_use,
        "switches": switches[:MAX_SWITCHES], "switches_truncated": len(switches) > MAX_SWITCHES,
        "suggested_additions": suggestions, "daily": daily_series, "contacts": contact_list,
        "internal_contacts": internal_list, "towers": tower_list, "notes": notes,
    }
