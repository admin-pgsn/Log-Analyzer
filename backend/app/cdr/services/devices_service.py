"""D2-09 – number <-> IMEI / IMSI associations.

IMEI and IMSI in a CDR describe the a-party's (served subscriber's) device and
SIM, so associations are built from the a-party side only. An association is an
observation in records; it is not verified subscriber identity, and a device or
SIM change is not by itself evidence of wrongdoing.
"""

from __future__ import annotations

from typing import Any

import psycopg

from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters

NOTES = [
    "Associations are observed from a-party records only (the IMEI/IMSI belong to the served subscriber's device/SIM).",
    "An observed association is not verified subscriber identity.",
    "A SIM or device change is common (new phone, dual-SIM, repair) and is not evidence of fraud on its own.",
]


def _add(store: dict, key: str, row: dict, max_ids: int) -> None:
    item = store.get(key)
    if item is None:
        store[key] = {
            "value": key, "record_count": row["record_count"], "first_observed": row["first_observed"],
            "last_observed": row["last_observed"], "supporting_record_ids": list(row["record_ids"])[:max_ids],
        }
        return
    item["record_count"] += row["record_count"]
    item["first_observed"] = min(item["first_observed"], row["first_observed"])
    item["last_observed"] = max(item["last_observed"], row["last_observed"])
    room = max_ids - len(item["supporting_record_ids"])
    if room > 0:
        item["supporting_record_ids"].extend(row["record_ids"][:room])


def _sorted(store: dict) -> list[dict]:
    return sorted(store.values(), key=lambda i: (i["first_observed"], i["value"]))


def device_associations(
    conn: psycopg.Connection, f: CdrFilters, *, number: str | None, imei: str | None, max_ids: int
) -> dict[str, Any]:
    scoped = CdrFilters(**f.__dict__)
    if number:
        scoped.number, scoped.number_match, scoped.party_role = number, "exact", "a_party"
    rows = repo.device_aggregates(conn, scoped, max_ids)
    if imei:
        # Keep every association of the numbers that used this IMEI.
        nums = sorted({r["number"] for r in rows if r["imei"] == imei})
        rows = [r for r in rows if r["number"] in nums]

    num_imeis: dict[str, dict] = {}
    num_imsis: dict[str, dict] = {}
    no_imei: dict[str, int] = {}
    imei_nums: dict[str, dict] = {}
    for r in rows:
        n = r["number"]
        num_imeis.setdefault(n, {})
        num_imsis.setdefault(n, {})
        if r["imei"]:
            _add(num_imeis[n], r["imei"], r, max_ids)
            _add(imei_nums.setdefault(r["imei"], {}), n, r, max_ids)
        else:
            no_imei[n] = no_imei.get(n, 0) + r["record_count"]
        if r["imsi"]:
            _add(num_imsis[n], r["imsi"], r, max_ids)

    timelines: dict[str, list] = {n: [] for n in num_imeis}
    if num_imeis:
        for ev in repo.device_timeline(conn, scoped, sorted(num_imeis)):
            if not ev["imei"]:
                continue
            segs = timelines[ev["number"]]
            if segs and segs[-1]["imei"] == ev["imei"]:
                segs[-1]["to"] = ev["event_timestamp"]
                segs[-1]["record_count"] += 1
                segs[-1]["last_record_id"] = ev["record_id"]
            else:
                segs.append({"imei": ev["imei"], "from": ev["event_timestamp"], "to": ev["event_timestamp"],
                             "record_count": 1, "first_record_id": ev["record_id"],
                             "last_record_id": ev["record_id"]})

    number_to_imeis = []
    for n in sorted(num_imeis):
        imeis = _sorted(num_imeis[n])
        number_to_imeis.append({
            "number": n, "imei_count": len(imeis), "imsi_count": len(num_imsis[n]),
            "multiple_imeis": len(imeis) > 1, "imeis": imeis, "imsis": _sorted(num_imsis[n]),
            "records_without_imei": no_imei.get(n, 0), "timeline": timelines.get(n, []),
            "changes": max(len(timelines.get(n, [])) - 1, 0),
        })
    number_to_imeis.sort(key=lambda x: (-x["imei_count"], x["number"]))
    imei_to_numbers = sorted(
        ({"imei": i, "number_count": len(v), "multiple_numbers": len(v) > 1, "numbers": _sorted(v)}
         for i, v in imei_nums.items()),
        key=lambda x: (-x["number_count"], x["imei"]),
    )
    graph_nodes = [{"id": f"number:{n['number']}", "type": "number", "label": n["number"]} for n in number_to_imeis]
    graph_nodes += [{"id": f"imei:{i['imei']}", "type": "imei", "label": i["imei"]} for i in imei_to_numbers]
    graph_edges = [
        {"id": f"number:{n['number']}->imei:{i['value']}", "source": f"number:{n['number']}",
         "target": f"imei:{i['value']}", "record_count": i["record_count"],
         "first_observed": i["first_observed"], "last_observed": i["last_observed"]}
        for n in number_to_imeis for i in n["imeis"]
    ]
    return {
        "number_to_imeis": number_to_imeis,
        "imei_to_numbers": imei_to_numbers,
        "shared_imeis": [i for i in imei_to_numbers if i["multiple_numbers"]],
        "numbers_with_multiple_imeis": [n["number"] for n in number_to_imeis if n["multiple_imeis"]],
        "graph": {"nodes": graph_nodes, "edges": graph_edges},
        "notes": NOTES,
    }
