"""Location foundation for D3-02 / D3-03 / D3-04 / D3-07 (Phase 1, development).

CDR records come ONLY through the Step 8 ``IntegrationGateway`` (C-01, PROPOSED) with a
``CallerContext`` built from the request's ALLOW decisions for the case. Each record's cell
is matched to the tower version valid at the event time by EXACT logical key (matching tier
T1, plan 5.3). Tiers T2-T4 are PROPOSED and not used; a record without a match is
**unlocated** with a reason - never the "nearest" tower.

Whose location? The cell describes the party named by ``cell_attribution`` (v2.1 rule).
For an identifier the location applies only if that identifier belongs to the attributed
party; ``target``/``unknown`` attribution is reported as unresolved, never assumed.

Tower-based locations are approximate serving-tower sites, not device positions.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import Float, and_, cast, func, or_, select

from app.cdr.domain.geo import haversine_m, polygon_problem, polygon_wkt
from app.cdr.domain.tower_key import TowerKeyError, normalise
from app.cdr.integrations.models import (
    AttributionRole,
    CdrQuery,
    CdrRecord,
    CellAttribution,
    EntityRef,
)
from app.cdr.integrations.sources import CallerContext, PageRequest
from app.cdr.models.tower import CellTowerVersion, GeographyPoint
from app.cdr.outbox.writer import append_event
from app.cdr.schemas.validators import check_time_range
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.security.pseudonymisation import IdentifierType
from app.cdr.security.sensitive import MaskedIdentifier
from app.cdr.services.errors import ServiceRefused

RULE_VERSION = "d3-location-v1"
PAGE_SIZE = 500
MAX_RECORDS = 20_000  # processing cap for analyses (partial result beyond it)
ROUTE_NOTICE = "Sequence of serving-tower sites - not a travelled route or a device position."


class AnalysisEvent(StrEnum):
    """Audit events of location reads and analyses (PROPOSED names)."""

    LOCATION_VIEWED = "location.viewed"
    ANALYSIS_RUN = "analysis.run"


@dataclass(frozen=True)
class Entity:
    kind: str
    value: str

    @classmethod
    def parse(cls, kind: str, value: str) -> Entity:
        try:
            ref = EntityRef(kind=kind, value=value)
        except Exception:  # noqa: BLE001 - never echo the value
            raise ServiceRefused("invalid_identifier") from None
        return cls(ref.kind.value, ref.value)

    def ref(self) -> EntityRef:
        return EntityRef(kind=self.kind, value=self.value)


@dataclass
class TowerMatch:
    tower_version_id: str
    logical_key: str
    generation: str
    latitude: float | None
    longitude: float | None
    site_name: str | None
    district: str | None
    area_code: int | None
    coordinates_status: str
    cell_attribution: str = "unknown"

    @property
    def site_key(self) -> str | None:
        if self.latitude is None or self.longitude is None:
            return None
        return f"{self.latitude:.6f},{self.longitude:.6f}"

    def as_dict(self) -> dict:
        return {
            "tower_version_id": self.tower_version_id,
            "logical_key": self.logical_key,
            "network_generation": self.generation,
            "latitude": self.latitude,
            "longitude": self.longitude,
            "site_name": self.site_name,
            "district": self.district,
            "coordinates_status": self.coordinates_status,
        }


@dataclass
class LocatedRecord:
    record: CdrRecord
    generation: str | None = None
    logical_key: str | None = None
    tower: TowerMatch | None = None
    reason: str | None = None  # why unlocated
    area_code_mismatch: bool = False

    @property
    def located(self) -> bool:
        return self.tower is not None and self.tower.site_key is not None


@dataclass
class RecordSet:
    case_id: str
    records: list[LocatedRecord] = field(default_factory=list)
    partial: bool = False


# --------------------------------------------------------------------------- helpers
def entity_role(record: CdrRecord, entity: Entity) -> str | None:
    for party in record.parties:
        for identifier in party.identifiers:
            if identifier.kind.value == entity.kind and identifier.value == entity.value:
                return party.role.value
    return None


def applies_to(record: CdrRecord, entity: Entity) -> bool | None:
    """True/False whether the record's cell describes ``entity``; None when unresolved."""
    attributed = record.cell_attribution.party_role.value
    if attributed not in ("a_party", "b_party"):
        return None
    return entity_role(record, entity) == attributed


def location_status(item: LocatedRecord, entity: Entity | None) -> str:
    if entity is not None:
        applies = applies_to(item.record, entity)
        if applies is None:
            return "attribution_unresolved"
        if applies is False:
            return "not_attributed"
    return "located" if item.located else "unlocated"


def _cell_key(record: CdrRecord) -> tuple[str | None, str | None, str | None]:
    """(generation, logical key, reason) of the record's start cell."""
    if not record.cells:
        return None, None, "no_cell_data"
    cell = next((c for c in record.cells if c.position == "start"), record.cells[0])
    canonical = cell.canonical
    if canonical is None:
        return None, None, "raw_cell_only"
    try:
        key = normalise(
            canonical.network_generation,
            canonical.mcc,
            canonical.mnc,
            "" if canonical.area_code is None else str(canonical.area_code),
            str(canonical.cell_identity),
            cell_id_kind=canonical.cell_id_kind,
        )
    except TowerKeyError:
        return canonical.network_generation, None, "invalid_cell"
    return canonical.network_generation, key.logical_key, None


def _raw_cell_pair(record: CdrRecord) -> tuple[int, int] | None:
    """(area code, cell identity) of a raw-only start cell when both are plain decimal numbers."""
    if not record.cells:
        return None
    cell = next((c for c in record.cells if c.position == "start"), record.cells[0])
    raw = cell.raw.model_dump() if hasattr(cell.raw, "model_dump") else dict(cell.raw)
    area, ident = raw.get("area_code_raw"), raw.get("cell_id_raw")
    if not (isinstance(area, str) and isinstance(ident, str)):
        return None
    if not (area.isascii() and area.isdigit() and ident.isascii() and ident.isdigit()):
        return None
    return int(area), int(ident)


def _audit(runtime, ctx: SecurityContext, case_id: str, details: dict, event=None) -> None:
    with runtime.sessions.begin() as session:
        append_event(
            session,
            event_type=event or AnalysisEvent.ANALYSIS_RUN,  # type: ignore[arg-type]
            aggregate_key=f"case_analysis:{case_id}",
            actor=ctx.principal.subject_id,
            target_type="case",
            target_id=case_id,
            case_id=case_id,
            details=details | {"rule_version": RULE_VERSION, "request_id": ctx.request_id},
        )


def _range(time_from: datetime, time_to: datetime, settings) -> None:
    for value in (time_from, time_to):
        if value.tzinfo is None or value.utcoffset() is None:
            raise ServiceRefused("timestamp_without_offset")
    if time_to <= time_from:
        raise ServiceRefused("time_range_invalid")
    try:
        check_time_range(time_from, time_to, max_days=settings.max_query_range_days)
    except ValueError:
        raise ServiceRefused("time_range_too_long") from None


# --------------------------------------------------------------------------- service
class LocationService:
    def __init__(self, runtime) -> None:
        self._runtime = runtime
        self._gateway = runtime.gateway
        self._sessions = runtime.sessions
        self._settings = runtime.settings

    # ------------------------------------------------------------------ data
    def caller(self, ctx: SecurityContext, operation: ProtectedOperation, case_id: str):
        return CallerContext.for_case(ctx, operation, case_id)

    def fetch(
        self,
        caller: CallerContext,
        time_from: datetime,
        time_to: datetime,
        entities: Iterable[Entity] = (),
        event_types: tuple[str, ...] | None = None,
        *,
        cap: int = MAX_RECORDS,
    ) -> RecordSet:
        _range(time_from, time_to, self._settings)
        query = CdrQuery(
            time_from=time_from,
            time_to=time_to,
            entities=tuple(e.ref() for e in entities),
            event_types=event_types,
            include_unknown_attribution=True,
        )
        result = RecordSet(caller.case_id)
        cursor = None
        records: list[CdrRecord] = []
        while True:
            page = self._gateway.cdr_query(
                caller, query, PageRequest(limit=PAGE_SIZE, cursor=cursor)
            )
            records.extend(page.items)
            cursor = page.next_cursor
            if not cursor:
                break
            if len(records) >= cap:
                result.partial = True
                break
        result.records = self.resolve(records[:cap])
        return result

    def resolve(self, records: list[CdrRecord]) -> list[LocatedRecord]:
        items = []
        keys: set[str] = set()
        raw_pairs: set[tuple[int, int]] = set()
        for record in records:
            generation, key, reason = _cell_key(record)
            item = LocatedRecord(record, generation, key, None, reason)
            if reason == "raw_cell_only":
                pair = _raw_cell_pair(record)
                if pair is not None:
                    raw_pairs.add(pair)
            items.append(item)
            if key:
                keys.add(key)
        versions: dict[str, list[CellTowerVersion]] = defaultdict(list)
        by_raw: dict[tuple[int, int], list[CellTowerVersion]] = defaultdict(list)
        if keys or raw_pairs:
            with self._sessions() as session:
                if keys:
                    for row in session.scalars(
                        select(CellTowerVersion).where(CellTowerVersion.logical_key.in_(sorted(keys)))
                    ):
                        session.expunge(row)
                        versions[row.logical_key].append(row)
                if raw_pairs:
                    for row in session.scalars(
                        select(CellTowerVersion).where(
                            or_(
                                *(
                                    and_(
                                        CellTowerVersion.area_code == area,
                                        CellTowerVersion.cell_identity == cell,
                                    )
                                    for area, cell in sorted(raw_pairs)
                                )
                            )
                        )
                    ):
                        session.expunge(row)
                        by_raw[(row.area_code, row.cell_identity)].append(row)
        for item in items:
            at = item.record.event_start
            if item.logical_key is None:
                if item.reason == "raw_cell_only" and _raw_cell_pair(item.record) is not None:
                    self._match_raw_cell(item, by_raw, at)
                continue
            match = next(
                (
                    v
                    for v in versions.get(item.logical_key, ())
                    if v.valid_from <= at and (v.valid_to is None or at < v.valid_to)
                ),
                None,
            )
            if match is None:
                item.reason = "no_tower_match"
                continue
            self._attach_tower(item, match)
        return items

    @staticmethod
    def _attach_tower(item: LocatedRecord, match: CellTowerVersion) -> None:
        item.tower = TowerMatch(
            tower_version_id=str(match.tower_version_id),
            logical_key=match.logical_key,
            generation=match.network_generation,
            latitude=float(match.latitude) if match.latitude is not None else None,
            longitude=float(match.longitude) if match.longitude is not None else None,
            site_name=match.site_name,
            district=match.district,
            area_code=match.area_code,
            coordinates_status=match.coordinates_status,
            cell_attribution=match.cell_attribution,
        )
        if item.tower.site_key is None:
            item.reason = "tower_without_coordinates"
        cell = next((c for c in item.record.cells if c.canonical is not None), None)
        if (
            cell is not None
            and match.area_code is not None
            and cell.canonical.area_code is not None
            and match.area_code != cell.canonical.area_code
        ):
            item.area_code_mismatch = True
        # Tower master data owns the attribution when the source did not declare one.
        if (
            item.record.cell_attribution.party_role.value == "unknown"
            and match.cell_attribution in ("a_party", "b_party")
        ):
            item.record = item.record.model_copy(
                update={
                    "cell_attribution": CellAttribution(
                        party_role=AttributionRole(match.cell_attribution),
                        basis="d3_tower_master",
                    )
                }
            )

    def _match_raw_cell(
        self,
        item: LocatedRecord,
        by_raw: dict[tuple[int, int], list[CellTowerVersion]],
        at: datetime,
    ) -> None:
        """Resolve a raw-only source cell (D1 supplies no MCC/MNC) against tower master data.

        Exact (area code, cell identity) match among versions valid at the event time. Several
        distinct towers (different operators/generations) are AMBIGUOUS and stay unlocated:
        nothing is guessed, the nearest tower is never used.
        """
        pair = _raw_cell_pair(item.record)
        valid = [
            v
            for v in by_raw.get(pair, ())
            if v.valid_from <= at and (v.valid_to is None or at < v.valid_to)
        ] if pair else []
        if not valid:
            item.reason = "no_tower_match"
            return
        if len({v.logical_key for v in valid}) > 1:
            item.reason = "ambiguous_tower_match"
            return
        match = valid[0]
        item.generation, item.logical_key, item.reason = match.network_generation, match.logical_key, None
        self._attach_tower(item, match)

    # ------------------------------------------------------------------ event view
    def event_dict(self, item: LocatedRecord, entity: Entity | None, case_id: str) -> dict:
        record = item.record
        status = location_status(item, entity)
        counterparts = []
        for party in record.parties:
            for identifier in party.identifiers:
                if entity is not None and (
                    identifier.kind.value == entity.kind and identifier.value == entity.value
                ):
                    continue
                counterparts.append(
                    {
                        "role": party.role.value,
                        "kind": identifier.kind.value,
                        "value": MaskedIdentifier(
                            IdentifierType(identifier.kind.value), identifier.value, case_id=case_id
                        ).rendered(),
                    }
                )
        ref = record.source_record_ref
        return {
            "record_id": record.record_id,
            "event_type": record.event_type.value,
            "event_start": record.event_start.isoformat(),
            "event_end": record.event_end.isoformat() if record.event_end else None,
            "duration_seconds": record.duration_seconds,
            "role": entity_role(record, entity) if entity else None,
            "attribution": record.cell_attribution.party_role.value,
            "location_status": status,
            "unlocated_reason": item.reason if status == "unlocated" else None,
            "network_generation": item.generation,
            "tower": item.tower.as_dict() if (item.tower and status == "located") else None,
            "area_code_mismatch": item.area_code_mismatch,
            "counterparts": counterparts,
            "source": {
                "evidence_id": record.evidence_id or (ref.evidence_id if ref else None),
                "row_number": ref.row_number if ref else None,
                "import_id": record.import_id,
            },
        }

    # ------------------------------------------------------------------ D3-03 timeline
    def timeline(
        self,
        ctx: SecurityContext,
        case_id: str,
        entity: Entity,
        time_from: datetime,
        time_to: datetime,
        *,
        event_types: tuple[str, ...] | None,
        limit: int,
        cursor: str | None,
    ) -> tuple[list[dict], str | None, dict]:
        caller = self.caller(ctx, ProtectedOperation.LOCATION_READ, case_id)
        _range(time_from, time_to, self._settings)
        query = CdrQuery(
            time_from=time_from,
            time_to=time_to,
            entities=(entity.ref(),),
            event_types=event_types,
            include_unknown_attribution=True,
        )
        page = self._gateway.cdr_query(caller, query, PageRequest(limit=limit, cursor=cursor))
        items = self.resolve(list(page.items))
        events = [self.event_dict(i, entity, case_id) for i in items]
        summary = dict(Counter(e["location_status"] for e in events))
        _audit(
            self._runtime,
            ctx,
            case_id,
            {"view": "timeline", "entity_count": 1, "returned": len(events)},
            AnalysisEvent.LOCATION_VIEWED,
        )
        return (
            events,
            page.next_cursor,
            {"location_status_counts": summary, "consistency": str(page.consistency)},
        )

    # ------------------------------------------------------------------ D3-02 map
    def map_view(
        self,
        ctx: SecurityContext,
        case_id: str,
        time_from: datetime,
        time_to: datetime,
        entities: list[Entity],
        generations: set[str] | None,
    ) -> dict:
        caller = self.caller(ctx, ProtectedOperation.LOCATION_READ, case_id)
        data = self.fetch(caller, time_from, time_to, entities)
        towers: dict[str, dict] = {}
        unlocated: Counter[str] = Counter()
        for item in data.records:
            if generations and item.generation not in generations:
                continue
            if entities:
                statuses = {location_status(item, e) for e in entities}
                status = "located" if "located" in statuses else sorted(statuses)[0]
            else:
                status = location_status(item, None)
            if status != "located":
                unlocated[item.reason if status == "unlocated" else status] += 1
                continue
            t = item.tower
            entry = towers.setdefault(
                t.tower_version_id,
                t.as_dict() | {"event_count": 0, "first_seen": None, "last_seen": None},
            )
            entry["event_count"] += 1
            ts = item.record.event_start.isoformat()
            entry["first_seen"] = min(filter(None, [entry["first_seen"], ts]))
            entry["last_seen"] = max(filter(None, [entry["last_seen"], ts]))
        sites: dict[str, dict] = {}
        for t in towers.values():
            key = f"{t['latitude']:.6f},{t['longitude']:.6f}"
            site = sites.setdefault(
                key,
                {
                    "latitude": t["latitude"],
                    "longitude": t["longitude"],
                    "site_name": t["site_name"],
                    "tower_version_ids": [],
                    "generations": [],
                    "event_count": 0,
                },
            )
            site["tower_version_ids"].append(t["tower_version_id"])
            site["generations"] = sorted(set(site["generations"]) | {t["network_generation"]})
            site["event_count"] += t["event_count"]
        _audit(
            self._runtime,
            ctx,
            case_id,
            {"view": "map", "entity_count": len(entities), "towers": len(towers)},
            AnalysisEvent.LOCATION_VIEWED,
        )
        return {
            "towers": sorted(towers.values(), key=lambda t: t["logical_key"]),
            "sites": sorted(
                sites.values(), key=lambda s: (-s["event_count"], s["latitude"], s["longitude"])
            ),
            "unlocated": dict(sorted(unlocated.items())),
            "records_considered": len(data.records),
            "partial": data.partial,
            "map_data": "UNAVAILABLE (DR-17): no base map or boundary data; tower points only",
        }

    # ------------------------------------------------------------------ D3-04 movement
    def movement(
        self,
        ctx: SecurityContext,
        case_id: str,
        entity: Entity,
        time_from: datetime,
        time_to: datetime,
    ) -> dict:
        caller = self.caller(ctx, ProtectedOperation.LOCATION_READ, case_id)
        data = self.fetch(caller, time_from, time_to, [entity])
        ordered = sorted(data.records, key=lambda i: (i.record.event_start, i.record.record_id))
        stays: list[dict] = []
        pending_gap: Counter[str] = Counter()
        segments: list[dict] = []
        for item in ordered:
            status = location_status(item, entity)
            if status != "located":
                pending_gap[status if status != "unlocated" else (item.reason or "unlocated")] += 1
                continue
            t = item.tower
            ts = item.record.event_start
            if stays and stays[-1]["site_key"] == t.site_key and not pending_gap:
                stay = stays[-1]
                stay["last_seen"] = ts
                stay["event_count"] += 1
                stay["record_ids"].append(item.record.record_id)
                if t.tower_version_id not in stay["tower_version_ids"]:
                    stay["tower_version_ids"].append(t.tower_version_id)
                continue
            if stays:
                prev = stays[-1]
                segments.append(
                    {
                        "from_stay": len(stays) - 1,
                        "to_stay": len(stays),
                        "depart": prev["last_seen"].isoformat(),
                        "arrive": ts.isoformat(),
                        "elapsed_seconds": int((ts - prev["last_seen"]).total_seconds()),
                        "straight_line_distance_m": round(
                            haversine_m(
                                prev["latitude"], prev["longitude"], t.latitude, t.longitude
                            ),
                            1,
                        ),
                        "same_site": prev["site_key"] == t.site_key,
                        "uncertain": bool(pending_gap),
                        "events_without_location_between": dict(pending_gap),
                    }
                )
            pending_gap = Counter()
            stays.append(
                {
                    "site_key": t.site_key,
                    "latitude": t.latitude,
                    "longitude": t.longitude,
                    "site_name": t.site_name,
                    "first_seen": ts,
                    "last_seen": ts,
                    "event_count": 1,
                    "record_ids": [item.record.record_id],
                    "tower_version_ids": [t.tower_version_id],
                }
            )
        for stay in stays:
            stay["first_seen"] = stay["first_seen"].isoformat()
            stay["last_seen"] = stay["last_seen"].isoformat()
            stay["record_ids"] = stay["record_ids"][:50]
        counts = Counter(location_status(i, entity) for i in ordered)
        _audit(
            self._runtime,
            ctx,
            case_id,
            {"view": "movement", "entity_count": 1, "stays": len(stays)},
            AnalysisEvent.LOCATION_VIEWED,
        )
        return {
            "stays": stays,
            "segments": segments,
            "trailing_events_without_location": dict(pending_gap),
            "location_status_counts": dict(counts),
            "records_considered": len(ordered),
            "partial": data.partial,
            "notice": ROUTE_NOTICE,
            "limitations": [
                "Distances are straight lines between serving-tower sites, not travelled "
                "distances.",
                "No speed or travel time is inferred (DR-18 thresholds PENDING).",
                "Segments with events lacking a location between them are marked uncertain.",
            ],
        }

    # ------------------------------------------------------------------ D3-07 geographic search
    def towers_in_area(
        self, area: dict, time_from: datetime, time_to: datetime
    ) -> list[CellTowerVersion]:
        t = CellTowerVersion
        stmt = select(t).where(
            t.location.is_not(None),
            t.valid_from < time_to,
            or_(t.valid_to.is_(None), t.valid_to > time_from),
        )
        if area["type"] == "circle":
            point = cast(
                func.public.ST_SetSRID(
                    func.public.ST_MakePoint(
                        cast(area["longitude"], Float), cast(area["latitude"], Float)
                    ),
                    4326,
                ),
                GeographyPoint(),
            )
            stmt = stmt.where(func.public.ST_DWithin(t.location, point, area["radius_m"]))
        elif area["type"] == "polygon":
            points = [(v["latitude"], v["longitude"]) for v in area["points"]]
            problem = polygon_problem(points)
            if problem:
                raise ServiceRefused(problem)
            shape = func.public.ST_GeomFromText(polygon_wkt(points), 4326)
            stmt = stmt.where(func.public.ST_Covers(shape, func.public.geometry(t.location)))
        else:
            stmt = stmt.where(
                and_(
                    t.latitude.between(area["min_lat"], area["max_lat"]),
                    t.longitude.between(area["min_lon"], area["max_lon"]),
                )
            )
        with self._sessions() as session:
            rows = list(session.scalars(stmt.order_by(t.logical_key, t.valid_from)))
            for row in rows:
                session.expunge(row)
            return rows

    def geo_search(
        self,
        ctx: SecurityContext,
        case_id: str,
        area: dict,
        time_from: datetime,
        time_to: datetime,
        *,
        result: str,
        entities: list[Entity],
        limit: int,
        offset: int,
    ) -> tuple[list[dict], int | None, dict]:
        caller = self.caller(ctx, ProtectedOperation.LOCATION_READ, case_id)
        _range(time_from, time_to, self._settings)
        rows = self.towers_in_area(area, time_from, time_to)
        meta = {"towers_in_area": len(rows), "partial": False}
        if result == "towers":
            from app.cdr.services.towers import tower_dict

            items = [tower_dict(r) for r in rows]
        else:
            ids = {str(r.tower_version_id) for r in rows}
            data = self.fetch(caller, time_from, time_to, entities)
            meta["partial"] = data.partial
            items = []
            for item in sorted(
                data.records, key=lambda i: (i.record.event_start, i.record.record_id)
            ):
                if item.tower is None or item.tower.tower_version_id not in ids:
                    continue
                if entities and not any(location_status(item, e) == "located" for e in entities):
                    continue
                if not entities and location_status(item, None) != "located":
                    continue
                items.append(self.event_dict(item, None, case_id))
        page = items[offset : offset + limit]
        next_offset = offset + limit if offset + limit < len(items) else None
        meta["total"] = len(items)
        _audit(
            self._runtime,
            ctx,
            case_id,
            {
                "view": "geo_search",
                "area_type": area["type"],
                "result": result,
                "entity_count": len(entities),
                "total": len(items),
            },
            AnalysisEvent.LOCATION_VIEWED,
        )
        return page, next_offset, meta


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


__all__ = ["Entity", "LocationService", "RULE_VERSION", "applies_to", "location_status"]
