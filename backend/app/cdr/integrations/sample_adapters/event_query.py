"""DEV-ONLY ``AuditQuery`` (C-05) and ``CustodyQuery`` (C-06) over SYNTHETIC fixtures.

Ports ``audit_query`` / ``custody_query``, adapter key ``dev_sample`` (decision O-2: separate
from the Step 6 delivery ports ``audit_store`` / ``custody_store``). Read-only fixtures
``audit_events.jsonl`` / ``custody_events.jsonl``; events of the caller's case only, sorted
by (occurred_at, event_id); query-bound cursors without identifiers. Paging consistency
(O-9) is PENDING -> UNSPECIFIED. Refused in production.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC
from pathlib import Path

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import canonical_json
from app.cdr.integrations.models import EventFilter, EventView, parse_items
from app.cdr.integrations.sources import (
    MAX_PAGE_LIMIT,
    CallerContext,
    CallerContextError,
    Consistency,
    Page,
    PageRequest,
    SourceCapabilities,
)
from app.cdr.integrations.sample_adapters.cdr_source import SampleCursors
from app.cdr.integrations.sample_adapters.sample_data import FIXTURE_ROOT, read_jsonl

FILTERS = frozenset({"time_range", "event_types", "target"})


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    return caller


def _sort_key(event: EventView) -> tuple[str, str]:
    return (event.occurred_at.astimezone(UTC).isoformat(), str(event.event_id))


class _SampleEvents:
    def __init__(self, events: tuple[EventView, ...]) -> None:
        by_case: dict[str, list[EventView]] = defaultdict(list)
        for event in events:
            if event.case_id is not None:
                by_case[event.case_id].append(event)
        self._by_case = {case: sorted(items, key=_sort_key) for case, items in by_case.items()}
        self._cursors = SampleCursors()

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    @staticmethod
    def _matches(event: EventView, flt: EventFilter, evidence_ref: str | None) -> bool:
        if evidence_ref is not None and event.target.id != evidence_ref:
            return False
        if flt.time_from is not None and event.occurred_at < flt.time_from:
            return False
        if flt.time_to is not None and event.occurred_at >= flt.time_to:
            return False
        if flt.event_types is not None and event.event_type not in flt.event_types:
            return False
        if flt.target_type is not None and event.target.type != flt.target_type:
            return False
        return flt.target_id is None or event.target.id == flt.target_id

    def _page(
        self,
        caller: CallerContext,
        flt: EventFilter,
        page: PageRequest,
        evidence_ref: str | None,
        op: str,
    ) -> Page[EventView]:
        material = canonical_json(
            {
                "case": caller.case_id,
                "f": flt.model_dump(mode="json"),
                "ref": evidence_ref,
                "op": op,
            }
        )
        after = self._cursors.decode(page.cursor, material)
        after_key = tuple(after) if after is not None else None
        selected: list[EventView] = []
        has_more = False
        for event in self._by_case.get(caller.case_id, []):
            if after_key is not None and _sort_key(event) <= after_key:
                continue
            if not self._matches(event, flt, evidence_ref):
                continue
            if len(selected) == page.limit:
                has_more = True
                break
            selected.append(event)
        next_cursor = (
            self._cursors.encode(material, list(_sort_key(selected[-1])))
            if has_more and selected
            else None
        )
        return Page(
            items=tuple(selected), next_cursor=next_cursor, consistency=Consistency.UNSPECIFIED
        )


class SampleAuditQuery(_SampleEvents):
    def query(
        self,
        caller: CallerContext,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]:
        return self._page(_require_caller(caller), event_filter, page, None, "audit")


class SampleCustodyQuery(_SampleEvents):
    def history(
        self,
        caller: CallerContext,
        evidence_ref: str | None,
        event_filter: EventFilter,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EventView]:
        return self._page(_require_caller(caller), event_filter, page, evidence_ref, "custody")


def load_sample_events(kind: str, root: Path = FIXTURE_ROOT) -> tuple[EventView, ...]:
    name = {"audit": "audit_events.jsonl", "custody": "custody_events.jsonl"}[kind]
    events, _ = parse_items(EventView, read_jsonl(name, root))
    if any(e.event_kind != kind for e in events):
        raise RuntimeError(f"SAMPLE {kind} fixture holds events of another kind")
    return events


def build_sample_audit_query(settings: Settings) -> SampleAuditQuery:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY SAMPLE audit query refused in production")
    return SampleAuditQuery(load_sample_events("audit"))


def build_sample_custody_query(settings: Settings) -> SampleCustodyQuery:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY SAMPLE custody query refused in production")
    return SampleCustodyQuery(load_sample_events("custody"))
