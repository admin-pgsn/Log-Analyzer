"""Location analyses D3-05 / D3-06 / D3-08 and the investigation summary D3-09 (Phase 1).

Explainable, deterministic results over the location foundation (``app.cdr.services.locations``):

* Common towers (D3-05): towers/sites seen for 2..N identifiers in a period, with per-
  identifier time spans and source record references. A shared tower is NOT evidence that
  people met.
* Co-location (D3-06): pairs of events of two identifiers at the same cell or site within an
  analyst-supplied time window (no default window, no score: DR-18 PENDING). Not proof of
  physical proximity or communication.
* Anomalies (D3-08): deterministic DATA-QUALITY rules (DQ-xx) and, when the analyst supplies the thresholds,
  movement indicators (LA-01 impossible travel, LA-02 rapid tower change, LA-03 possible cloning); no severity,
  no confidence. A movement rule without its thresholds is listed as PENDING, never run with an invented default.
* Summary (D3-09): observed counts, derived results and system warnings, kept separate; every
  derived item references its source records.

Every analysis is audited (``analysis.run``) without identifiers.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from datetime import datetime

from app.cdr.domain import movement
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.errors import ServiceRefused
from app.cdr.services.locations import (
    RULE_VERSION,
    Entity,
    LocatedRecord,
    LocationService,
    _audit,
    location_status,
)

MAX_ENTITIES = 10
MAX_OCCASIONS = 1000
MAX_REFS = 20
WINDOW_MIN_S, WINDOW_MAX_S = 1, 24 * 3600  # input bounds for the analyst-supplied window

COMMON_TOWER_LIMITATIONS = [
    "A shared serving tower or site shows that the identifiers used the same network cell or "
    "site in the period; it does not show that the people met or were together.",
    "Serving-tower locations are approximate; unlocated or unattributed records are excluded "
    "and counted separately.",
]
COLOCATION_LIMITATIONS = [
    "Events at the same cell/site within the chosen window are not proof of physical "
    "proximity, a meeting or communication.",
    "The time window is chosen by the analyst; no default or approved threshold exists "
    "(DR-18 PENDING). No strength or confidence score is calculated.",
]
ANOMALY_RULES = {
    "DQ-01": "Record without usable cell data (no cell or raw-only values)",
    "DQ-02": "Canonical cell without a tower version valid at the event time",
    "DQ-03": "Area code (TAC/LAC) in the record differs from the matched tower version",
    "DQ-04": "Cell attribution unknown or unresolved for the identifier",
    "DQ-05": "Two events at exactly the same time located at different sites",
    "DQ-06": "Matched tower version has no coordinates",
}
MOVEMENT_RULES = movement.RULES
MOVEMENT_REQUIRES = movement.REQUIRES


def _key(item: LocatedRecord, level: str) -> str | None:
    if not item.located:
        return None
    return item.tower.logical_key if level == "cell" else item.tower.site_key


def _check_entities(entities: list[Entity], minimum: int, maximum: int) -> None:
    if not minimum <= len(entities) <= maximum:
        raise ServiceRefused("entity_count_invalid")
    if len(set(entities)) != len(entities):
        raise ServiceRefused("entities_not_distinct")


class AnalysisService:
    def __init__(self, runtime) -> None:
        self._locations = LocationService(runtime)
        self._runtime = runtime

    def _data(self, ctx, case_id, operation, time_from, time_to, entities):
        caller = self._locations.caller(ctx, operation, case_id)
        return self._locations.fetch(caller, time_from, time_to, entities)

    # ------------------------------------------------------------------ D3-05
    def common_towers(
        self,
        ctx: SecurityContext,
        case_id: str,
        entities: list[Entity],
        time_from: datetime,
        time_to: datetime,
        *,
        level: str,
    ) -> dict:
        _check_entities(entities, 2, MAX_ENTITIES)
        if level not in ("cell", "site"):
            raise ServiceRefused("level_invalid")
        data = self._data(
            ctx, case_id, ProtectedOperation.INDICATOR_RUN, time_from, time_to, entities
        )
        per_key: dict[str, dict[int, list[LocatedRecord]]] = defaultdict(lambda: defaultdict(list))
        excluded: Counter[str] = Counter()
        for item in data.records:
            for index, entity in enumerate(entities):
                status = location_status(item, entity)
                if entity_in(item, entity):
                    if status == "located":
                        per_key[_key(item, level)][index].append(item)
                    else:
                        excluded[status if status != "unlocated" else item.reason] += 1
        results = []
        for key, by_entity in per_key.items():
            if len(by_entity) < 2:
                continue
            sample = next(iter(by_entity.values()))[0].tower
            results.append(
                {
                    "key": key,
                    "level": level,
                    "tower": sample.as_dict() if level == "cell" else None,
                    "site": {
                        "latitude": sample.latitude,
                        "longitude": sample.longitude,
                        "site_name": sample.site_name,
                    },
                    "entity_count": len(by_entity),
                    "per_entity": [
                        {
                            "entity_index": idx,
                            "event_count": len(items),
                            "first_seen": min(i.record.event_start for i in items).isoformat(),
                            "last_seen": max(i.record.event_start for i in items).isoformat(),
                            "record_ids": sorted(i.record.record_id for i in items)[:MAX_REFS],
                        }
                        for idx, items in sorted(by_entity.items())
                    ],
                }
            )
        results.sort(key=lambda r: (-r["entity_count"], r["key"]))
        _audit(
            self._runtime,
            ctx,
            case_id,
            {
                "analysis": "common_towers",
                "entity_count": len(entities),
                "level": level,
                "time_from": time_from.isoformat(),
                "time_to": time_to.isoformat(),
                "result_count": len(results),
                "partial": data.partial,
            },
        )
        return {
            "results": results,
            "excluded_events": dict(sorted(excluded.items())),
            "records_considered": len(data.records),
            "partial": data.partial,
            "rule_version": RULE_VERSION,
            "limitations": COMMON_TOWER_LIMITATIONS,
        }

    # ------------------------------------------------------------------ D3-06
    def co_location(
        self,
        ctx: SecurityContext,
        case_id: str,
        entities: list[Entity],
        time_from: datetime,
        time_to: datetime,
        *,
        window_seconds: int,
        match: str,
    ) -> dict:
        _check_entities(entities, 2, 2)
        if not WINDOW_MIN_S <= window_seconds <= WINDOW_MAX_S:
            raise ServiceRefused("window_out_of_bounds")
        if match not in ("cell", "site"):
            raise ServiceRefused("match_invalid")
        data = self._data(
            ctx, case_id, ProtectedOperation.INDICATOR_RUN, time_from, time_to, entities
        )
        a, b = entities
        located = {0: defaultdict(list), 1: defaultdict(list)}
        for item in data.records:
            for index, entity in ((0, a), (1, b)):
                if location_status(item, entity) == "located":
                    located[index][_key(item, match)].append(item)
        occasions = []
        partial = data.partial
        for key, a_items in sorted(located[0].items()):
            b_items = sorted(located[1].get(key, []), key=lambda i: i.record.event_start)
            if not b_items:
                continue
            times = [i.record.event_start.timestamp() for i in b_items]
            for ai in sorted(a_items, key=lambda i: i.record.event_start):
                t = ai.record.event_start.timestamp()
                lo, hi = (
                    bisect_left(times, t - window_seconds),
                    bisect_right(times, t + window_seconds),
                )
                for bi in b_items[lo:hi]:
                    if bi.record.record_id == ai.record.record_id:
                        continue  # the same record (both identifiers in it) is not a co-location
                    occasions.append(
                        {
                            "key": key,
                            "match": match,
                            "site": {
                                "latitude": ai.tower.latitude,
                                "longitude": ai.tower.longitude,
                                "site_name": ai.tower.site_name,
                            },
                            "a": {
                                "record_id": ai.record.record_id,
                                "time": ai.record.event_start.isoformat(),
                                "tower_version_id": ai.tower.tower_version_id,
                            },
                            "b": {
                                "record_id": bi.record.record_id,
                                "time": bi.record.event_start.isoformat(),
                                "tower_version_id": bi.tower.tower_version_id,
                            },
                            "delta_seconds": int(abs(bi.record.event_start.timestamp() - t)),
                        }
                    )
                    if len(occasions) >= MAX_OCCASIONS:
                        partial = True
                        break
                if partial and len(occasions) >= MAX_OCCASIONS:
                    break
        occasions.sort(key=lambda o: (o["a"]["time"], o["a"]["record_id"], o["b"]["record_id"]))
        _audit(
            self._runtime,
            ctx,
            case_id,
            {
                "analysis": "co_location",
                "entity_count": 2,
                "match": match,
                "window_seconds": window_seconds,
                "time_from": time_from.isoformat(),
                "time_to": time_to.isoformat(),
                "result_count": len(occasions),
                "partial": partial,
            },
        )
        return {
            "occasions": occasions,
            "records_considered": len(data.records),
            "partial": partial,
            "parameters": {"window_seconds": window_seconds, "match": match},
            "rule_version": RULE_VERSION,
            "limitations": COLOCATION_LIMITATIONS,
        }

    # ------------------------------------------------------------------ D3-08
    def anomalies(
        self,
        ctx: SecurityContext,
        case_id: str,
        entities: list[Entity],
        time_from: datetime,
        time_to: datetime,
        params: movement.MovementParams | None = None,
    ) -> dict:
        params, defaults_used = (params or movement.MovementParams()).with_defaults()  # proposed defaults for empty limits
        _check_entities(entities, 0, MAX_ENTITIES) if entities else None
        data = self._data(
            ctx, case_id, ProtectedOperation.INDICATOR_RUN, time_from, time_to, entities
        )
        findings: dict[str, list[str]] = defaultdict(list)
        for item in data.records:
            if item.reason in ("no_cell_data", "raw_cell_only", "invalid_cell"):
                findings["DQ-01"].append(item.record.record_id)
            elif item.reason == "no_tower_match":
                findings["DQ-02"].append(item.record.record_id)
            if item.area_code_mismatch:
                findings["DQ-03"].append(item.record.record_id)
            if item.reason == "tower_without_coordinates":
                findings["DQ-06"].append(item.record.record_id)
            for entity in entities:
                if (
                    entity_in(item, entity)
                    and location_status(item, entity) == "attribution_unresolved"
                ):
                    findings["DQ-04"].append(item.record.record_id)
        for entity in entities or [None]:
            by_time: dict[datetime, set] = defaultdict(set)
            refs: dict[datetime, list[str]] = defaultdict(list)
            for item in data.records:
                if location_status(item, entity) == "located" and (
                    entity is None or entity_in(item, entity)
                ):
                    by_time[item.record.event_start].add(item.tower.site_key)
                    refs[item.record.event_start].append(item.record.record_id)
            for ts, sites in by_time.items():
                if len(sites) > 1:
                    findings["DQ-05"].extend(refs[ts])
        results = [
            {
                "rule_id": rule,
                "rule_version": RULE_VERSION,
                "category": "data_quality",
                "description": ANOMALY_RULES[rule],
                "count": len(set(ids)),
                "record_ids": sorted(set(ids))[:MAX_REFS],
                "explanation": (
                    "Deterministic data-quality check; it describes the data, not a person."
                ),
            }
            for rule, ids in sorted(findings.items())
        ]
        movement_findings, pending = self._movement(data, entities, params)
        results.extend(movement_findings)
        _audit(
            self._runtime,
            ctx,
            case_id,
            {
                "analysis": "anomalies",
                "movement_parameters": sorted(params.as_dict()),
                "movement_defaults_used": sorted(defaults_used),
                "movement_rules": [f["rule_id"] for f in movement_findings],
                "entity_count": len(entities),
                "time_from": time_from.isoformat(),
                "time_to": time_to.isoformat(),
                "rules": sorted(findings),
                "partial": data.partial,
            },
        )
        return {
            "findings": results,
            "rules_evaluated": {**ANOMALY_RULES, **{r: MOVEMENT_RULES[r] for r in params.active_rules() if entities}},
            "rules_pending": pending,
            "movement_parameters": params.as_dict(),
            "movement_defaults_used": defaults_used,
            "movement_limitations": movement.LIMITATIONS,
            "records_considered": len(data.records),
            "partial": data.partial,
            "notice": "No severity or confidence is assigned (not approved). Findings are "
            "indicators for analyst review, not conclusions.",
        }

    def _movement(self, data, entities, params):
        """Movement indicators per identifier. Returns (findings, pending) where pending maps a rule id to why it was not run."""
        pending: dict[str, str] = {}
        for rule, description in MOVEMENT_RULES.items():
            missing = params.missing(rule)
            if missing:
                pending[rule] = f"{description}. Not evaluated: supply " + ", ".join(missing) + " (its default is switched off)."
        if not entities:
            for rule in params.active_rules():
                pending[rule] = f"{MOVEMENT_RULES[rule]}. Not evaluated: select at least one identifier."
            return [], pending
        merged: dict[str, dict] = {}
        for index, entity in enumerate(entities):
            events = [
                movement.Event(
                    record_id=str(item.record.record_id), time=item.record.event_start, site_key=item.tower.site_key,
                    latitude=item.tower.latitude, longitude=item.tower.longitude, site_name=item.tower.site_name,
                )
                for item in data.records
                if entity_in(item, entity) and location_status(item, entity) == "located"
                and item.tower.latitude is not None and item.tower.longitude is not None
            ]
            for rule, found in movement.evaluate(events, params).items():
                slot = merged.setdefault(rule, {"instances": [], "count": 0, "truncated": False})
                slot["count"] += found["count"]
                slot["truncated"] = slot["truncated"] or found["truncated"]
                slot["instances"].extend({"entity_index": index, **i} for i in found["instances"])
        findings = []
        for rule in params.active_rules():
            slot = merged.get(rule, {"instances": [], "count": 0, "truncated": False})
            ids = sorted({rid for i in slot["instances"] for rid in i["record_ids"]})
            findings.append({
                "rule_id": rule, "rule_version": RULE_VERSION, "category": "movement", "description": MOVEMENT_RULES[rule],
                "count": slot["count"], "record_ids": ids[:MAX_REFS], "instances": slot["instances"][: movement.MAX_INSTANCES],
                "instances_truncated": slot["truncated"] or len(slot["instances"]) > movement.MAX_INSTANCES,
                "explanation": "Movement indicator computed from the limits shown (yours, or the proposed defaults where you left one empty); it describes the records, not a person, and is not proof.",
            })
        return findings, pending

    # ------------------------------------------------------------------ D3-09
    def summary(
        self,
        ctx: SecurityContext,
        case_id: str,
        entities: list[Entity],
        time_from: datetime,
        time_to: datetime,
        *,
        window_seconds: int | None = None,
        operation: ProtectedOperation = ProtectedOperation.SUMMARY_READ,
    ) -> dict:
        if not 1 <= len(entities) <= MAX_ENTITIES:
            raise ServiceRefused("entity_count_invalid")
        caller = self._locations.caller(ctx, operation, case_id)
        data = self._locations.fetch(caller, time_from, time_to, entities)
        observed = {
            "records": len(data.records),
            "by_event_type": dict(Counter(i.record.event_type.value for i in data.records)),
            "first_event": min((i.record.event_start for i in data.records), default=None),
            "last_event": max((i.record.event_start for i in data.records), default=None),
            "location_status": dict(Counter(location_status(i, None) for i in data.records)),
            "towers_seen": len({i.tower.tower_version_id for i in data.records if i.located}),
        }
        for k in ("first_event", "last_event"):
            observed[k] = observed[k].isoformat() if observed[k] else None
        derived: dict = {"per_entity": []}
        for index, entity in enumerate(entities):
            mine = [i for i in data.records if entity_in(i, entity)]
            located = sorted(
                (i for i in mine if location_status(i, entity) == "located"),
                key=lambda i: (i.record.event_start, i.record.record_id),
            )
            top = Counter(i.tower.site_key for i in located).most_common(5)
            derived["per_entity"].append(
                {
                    "entity_index": index,
                    "records": len(mine),
                    "located_for_entity": len(located),
                    "first_located": located[0].record.event_start.isoformat() if located else None,
                    "last_located": located[-1].record.event_start.isoformat() if located else None,
                    "top_sites": [
                        {
                            "site_key": key,
                            "event_count": count,
                            "site_name": next(
                                i.tower.site_name for i in located if i.tower.site_key == key
                            ),
                            "record_ids": sorted(
                                i.record.record_id for i in located if i.tower.site_key == key
                            )[:MAX_REFS],
                        }
                        for key, count in top
                    ],
                }
            )
        if len(entities) >= 2:
            derived["common_towers"] = (
                self.common_towers(ctx, case_id, entities, time_from, time_to, level="site")[
                    "results"
                ][:10]
                if ctx.allowed(ProtectedOperation.INDICATOR_RUN, case_id)
                else "not_permitted"
            )
        if len(entities) == 2 and window_seconds:
            derived["co_location"] = (
                self.co_location(
                    ctx,
                    case_id,
                    entities,
                    time_from,
                    time_to,
                    window_seconds=window_seconds,
                    match="site",
                )["occasions"][:20]
                if ctx.allowed(ProtectedOperation.INDICATOR_RUN, case_id)
                else "not_permitted"
            )
        if ctx.allowed(ProtectedOperation.INDICATOR_RUN, case_id):
            derived["anomalies"] = self.anomalies(ctx, case_id, entities, time_from, time_to)[
                "findings"
            ]
        warnings = []
        if data.partial:
            warnings.append("Record limit reached: results cover only part of the period.")
        if observed["location_status"].get("unlocated"):
            warnings.append("Some records could not be located (see location_status).")
        warnings.append("Tower-based locations are approximate serving-tower sites.")
        _audit(
            self._runtime,
            ctx,
            case_id,
            {
                "analysis": "summary",
                "entity_count": len(entities),
                "time_from": time_from.isoformat(),
                "time_to": time_to.isoformat(),
            },
        )
        return {
            "case_id": case_id,
            "period": {"from": time_from.isoformat(), "to": time_to.isoformat()},
            "observed": observed,
            "derived": derived,
            "system_warnings": warnings,
            "rule_versions": {"location": RULE_VERSION},
            "data_limitations": COMMON_TOWER_LIMITATIONS[1:]
            + [
                "Map/boundary data unavailable (DR-17).",
                "Indicator thresholds pending (DR-18).",
            ],
        }


def entity_in(item: LocatedRecord, entity: Entity) -> bool:
    from app.cdr.services.locations import entity_role

    return entity_role(item.record, entity) is not None

