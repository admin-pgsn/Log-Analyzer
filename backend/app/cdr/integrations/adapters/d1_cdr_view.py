"""``CdrRecordSource`` adapter ``dev1_db_view`` over Developer 1's ``c01.v1`` view (IB-1).

Database-free skeleton: rows come from an injected ``D1RowProvider``. A future provider
will run ``VIEW_QUERY_SQL`` on a read-only connection; in IB-1 the SQL is documentation
only and is never executed. The adapter stays ``PROPOSED`` in ``app.cdr.core.location_config`` (the loader
refuses it) until the view, its roles and a provider exist.

Behaviour (C-01 port contract plus the approved IB-1 rules in ``d1_mapping``):

* one case per call (``caller.case_id``); a row of another case fails the whole call;
* only ``c01.v1`` rows are accepted (``c01.v0`` and unknown versions fail the whole call);
* records are sorted by (event start in UTC, record id) and paged with salted,
  query-bound cursors that contain no subscriber identifiers;
* ``Page.exclusions`` reports excluded records, dropped fields and missing canonical phone
  numbers (``missing.*``, OPEN-02) by reason name only.
  The counts describe the whole query (identical on every page): rows without a UTC time
  are always counted, other excluded rows when their start is inside the query range,
  dropped fields for records that match the query.

Case-level security is unchanged: the gateway builds and checks ``CallerContext``,
re-validates every item, and still fails the call on any foreign case.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from collections import Counter, defaultdict
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime
from typing import Any, Protocol, runtime_checkable

from app.cdr.domain.hashing import canonical_json
from app.cdr.integrations.adapters.d1_mapping import (
    ExclusionReason,
    MappingResult,
    map_rows,
    sorted_counts,
)
from app.cdr.integrations.models import CdrQuery, CdrRecord, EntitySummary, parse_items
from app.cdr.integrations.sources import (
    MAX_PAGE_LIMIT,
    MAX_RECORD_IDS_PER_GET,
    CallerContext,
    CallerContextError,
    Consistency,
    InvalidCursor,
    Page,
    PageRequest,
    SourceCapabilities,
    SourceContractViolation,
)
from app.cdr.security.pseudonymisation import IdentifierType

ADAPTER_KEY = "dev1_db_view"
ENTITY_SCHEMA_VERSION = "c01.v1"
FILTERS = frozenset({"time_range", "entities", "event_types", "include_unknown_attribution"})

# PROPOSED view name and query (CONTRACT_MATRIX section 2). NOT executed in IB-1.
VIEW_NAME = "cdr_contract.cdr_records_v1"
VIEW_QUERY_SQL = (
    "SELECT * FROM cdr_contract.cdr_records_v1 "
    "WHERE case_id = %(case_id)s "
    "ORDER BY event_start_utc NULLS FIRST, record_id"
)


@runtime_checkable
class D1RowProvider(Protocol):
    """Read-only source of ``c01.v1`` rows (dicts) for exactly one case.

    Contract: return rows of ``case_id`` only (the adapter verifies it); never write;
    raise ``SourceUnavailable`` / ``SourceTimeout`` instead of returning partial data.
    """

    def rows_for_case(
        self, case_id: str, *, timeout_seconds: float
    ) -> Iterable[Mapping[str, Any]]: ...

    def rows_by_ids(
        self, case_id: str, record_ids: tuple[str, ...], *, timeout_seconds: float
    ) -> Iterable[Mapping[str, Any]]: ...


class _Cursors:
    """Salted, query-bound cursors (per adapter instance). No identifiers inside."""

    def __init__(self) -> None:
        self._salt = secrets.token_bytes(16)

    def _tag(self, material: bytes) -> str:
        return hmac.new(self._salt, material, hashlib.sha256).hexdigest()[:24]

    def encode(self, material: bytes, position: Any) -> str:
        body = json.dumps({"q": self._tag(material), "a": position}, separators=(",", ":"))
        return base64.urlsafe_b64encode(body.encode()).decode().rstrip("=")

    def decode(self, token: str | None, material: bytes) -> Any:
        if token is None:
            return None
        try:
            body = json.loads(base64.urlsafe_b64decode(token + "=" * (-len(token) % 4)))
            tag, position = body["q"], body["a"]
        except (ValueError, TypeError, KeyError):
            raise InvalidCursor("cursor is malformed") from None
        if not isinstance(tag, str) or not hmac.compare_digest(tag, self._tag(material)):
            raise InvalidCursor("cursor does not belong to this query")
        return position


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    return caller


def _sort_key(record: CdrRecord) -> tuple[str, str]:
    return (record.event_start.astimezone(UTC).isoformat(), record.record_id)


def _matches(record: CdrRecord, query: CdrQuery) -> bool:
    if not query.time_from <= record.event_start < query.time_to:
        return False
    if query.event_types is not None and record.event_type not in query.event_types:
        return False
    if not query.include_unknown_attribution and record.cell_attribution.party_role == "unknown":
        return False
    if query.entities:
        present = {(i.kind, i.value) for p in record.parties for i in p.identifiers}
        if not any((e.kind, e.value) in present for e in query.entities):
            return False
    return True


def _in_range(start: datetime | None, query: CdrQuery) -> bool:
    return start is not None and query.time_from <= start < query.time_to


class D1CdrViewSource:
    """``CdrRecordSource`` for Developer 1's ``c01.v1`` projection (adapter ``dev1_db_view``)."""

    def __init__(self, rows: D1RowProvider) -> None:
        if not isinstance(rows, D1RowProvider):
            raise TypeError("a D1RowProvider is required")
        self._rows = rows
        self._cursors = _Cursors()

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    def _load(self, caller: CallerContext, timeout_seconds: float) -> MappingResult:
        rows = self._rows.rows_for_case(caller.case_id, timeout_seconds=timeout_seconds)
        return map_rows(rows, caller.case_id)

    # ------------------------------------------------------------------ query
    def query(
        self, caller: CallerContext, query: CdrQuery, page: PageRequest, *, timeout_seconds: float
    ) -> Page[CdrRecord]:
        caller = _require_caller(caller)
        material = canonical_json(
            {"case": caller.case_id, "q": query.model_dump(mode="json"), "op": "query"}
        )
        position = self._cursors.decode(page.cursor, material)
        if position is not None and not (
            isinstance(position, list)
            and len(position) == 2
            and all(isinstance(p, str) for p in position)
        ):
            raise InvalidCursor("cursor is malformed")
        after = tuple(position) if position is not None else None
        result = self._load(caller, timeout_seconds)

        counts: Counter[str] = Counter()
        matching: list[CdrRecord] = []
        for row in result.rows:
            if row.excluded is ExclusionReason.TIME_UNKNOWN or (
                row.excluded is not None and _in_range(row.event_start_utc, query)
            ):
                counts[row.excluded.value] += 1
            elif row.record is not None and _matches(row.record, query):
                matching.append(row.record)
                counts.update(d.value for d in row.dropped)
                counts.update(m.value for m in row.missing)
        matching.sort(key=_sort_key)

        selected = [r for r in matching if after is None or _sort_key(r) > after][: page.limit]
        has_more = bool(selected) and _sort_key(selected[-1]) < _sort_key(matching[-1])
        next_cursor = (
            self._cursors.encode(material, list(_sort_key(selected[-1]))) if has_more else None
        )
        return Page(
            items=tuple(selected),
            next_cursor=next_cursor,
            consistency=Consistency.UNSPECIFIED,
            unknown_fields=result.unknown_fields,
            exclusions=sorted_counts(counts),
        )

    # ------------------------------------------------------------------ get
    def get(
        self, caller: CallerContext, record_ids: tuple[str, ...], *, timeout_seconds: float
    ) -> tuple[CdrRecord, ...]:
        """Requested records of the caller's case. Excluded records are not returned."""
        caller = _require_caller(caller)
        if not 1 <= len(record_ids) <= MAX_RECORD_IDS_PER_GET:
            raise ValueError("too many record ids")
        wanted = set(record_ids)
        rows = self._rows.rows_by_ids(
            caller.case_id, tuple(record_ids), timeout_seconds=timeout_seconds
        )
        result = map_rows(rows, caller.case_id)
        records = [r.record for r in result.rows if r.record is not None]
        if any(r.record_id not in wanted for r in records):
            raise SourceContractViolation("provider returned records that were not requested")
        return tuple(sorted(records, key=_sort_key))

    # ------------------------------------------------------------------ entities (O-6)
    def list_entities(
        self,
        caller: CallerContext,
        kinds: tuple[IdentifierType, ...],
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EntitySummary]:
        """D3 PROPOSAL (O-6): identifiers of kept records only, sorted by (kind, value)."""
        caller = _require_caller(caller)
        material = canonical_json(
            {"case": caller.case_id, "kinds": sorted(k.value for k in kinds), "op": "entities"}
        )
        # Position is an index, never an identifier (port contract).
        offset = self._cursors.decode(page.cursor, material) or 0
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            raise InvalidCursor("cursor is malformed")
        stats: dict[tuple[str, str], list[Any]] = defaultdict(list)
        for row in self._load(caller, timeout_seconds).rows:
            record = row.record
            if record is None:
                continue
            seen: set[tuple[str, str]] = set()
            for party in record.parties:
                for ident in party.identifiers:
                    key = (ident.kind.value, ident.value)
                    if ident.kind not in kinds or key in seen:
                        continue
                    seen.add(key)
                    entry = stats[key] or [0, record.event_start, record.event_start]
                    entry[0] += 1
                    entry[1] = min(entry[1], record.event_start)
                    entry[2] = max(entry[2], record.event_start)
                    stats[key] = entry
        keys = sorted(stats)
        chunk = keys[offset : offset + page.limit]
        end = offset + len(chunk)
        raw = [
            {
                "schema_version": ENTITY_SCHEMA_VERSION,
                "case_id": caller.case_id,
                "kind": kind,
                "value": value,
                "record_count": stats[(kind, value)][0],
                "first_seen": stats[(kind, value)][1].isoformat(),
                "last_seen": stats[(kind, value)][2].isoformat(),
            }
            for kind, value in chunk
        ]
        items, _ = parse_items(EntitySummary, raw)
        next_cursor = self._cursors.encode(material, end) if end < len(keys) else None
        return Page(items=items, next_cursor=next_cursor, consistency=Consistency.UNSPECIFIED)


def build_d1_cdr_view_source(rows: D1RowProvider) -> D1CdrViewSource:
    """Factory taking an injected read-only row provider (no database in IB-1)."""
    return D1CdrViewSource(rows)
