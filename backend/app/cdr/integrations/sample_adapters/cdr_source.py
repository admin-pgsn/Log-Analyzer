"""DEV-ONLY ``CdrRecordSource`` (C-01, PROPOSED) over the SYNTHETIC SAMPLE-D3-v1 fixtures.

Port ``cdr_record_source``, adapter key ``dev_sample``. Behaviour follows the PROPOSED
contract: only the caller's case; sorted by (event_start, record_id); at most
``page.limit`` items; cursors bound to the query with a per-process salt and containing no
identifiers; a cursor used with another query raises ``InvalidCursor``.

``list_entities`` is a D3 PROPOSAL to Developer 1 (decision O-6), not an agreed operation.
Paging consistency (decision O-9) is PENDING, so this adapter reports ``UNSPECIFIED``.
Refused in production (factory, loader, safeguards; ``dev_only`` is absent from the image).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
from collections import defaultdict
from datetime import UTC
from pathlib import Path
from typing import Any

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import canonical_json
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
)
from app.cdr.security.pseudonymisation import IdentifierType
from app.cdr.integrations.sample_adapters.sample_data import FIXTURE_ROOT, active_fixture_root, read_jsonl

FILTERS = frozenset({"time_range", "entities", "event_types", "include_unknown_attribution"})


class SampleCursors:
    """Salted, query-bound cursors for the SAMPLE adapters (no identifiers inside)."""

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
        except Exception:  # noqa: BLE001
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


class SampleCdrRecordSource:
    def __init__(self, records: tuple[CdrRecord, ...]) -> None:
        by_case: dict[str, list[CdrRecord]] = defaultdict(list)
        for record in records:
            by_case[record.case_id].append(record)
        self._by_case = {case: sorted(items, key=_sort_key) for case, items in by_case.items()}
        self._cursors = SampleCursors()

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    # ------------------------------------------------------------------ query
    @staticmethod
    def _matches(record: CdrRecord, query: CdrQuery) -> bool:
        if not query.time_from <= record.event_start < query.time_to:
            return False
        if query.event_types is not None and record.event_type not in query.event_types:
            return False
        if (
            not query.include_unknown_attribution
            and record.cell_attribution.party_role == "unknown"
        ):
            return False
        if query.entities:
            present = {
                (ident.kind, ident.value) for party in record.parties for ident in party.identifiers
            }
            if not any((e.kind, e.value) in present for e in query.entities):
                return False
        return True

    def query(
        self, caller: CallerContext, query: CdrQuery, page: PageRequest, *, timeout_seconds: float
    ) -> Page[CdrRecord]:
        caller = _require_caller(caller)
        material = canonical_json(
            {"case": caller.case_id, "q": query.model_dump(mode="json"), "op": "query"}
        )
        after = self._cursors.decode(page.cursor, material)
        after_key = tuple(after) if after is not None else None
        selected: list[CdrRecord] = []
        has_more = False
        for record in self._by_case.get(caller.case_id, []):
            if after_key is not None and _sort_key(record) <= after_key:
                continue
            if not self._matches(record, query):
                continue
            if len(selected) == page.limit:
                has_more = True
                break
            selected.append(record)
        next_cursor = (
            self._cursors.encode(material, list(_sort_key(selected[-1])))
            if has_more and selected
            else None
        )
        return Page(
            items=tuple(selected), next_cursor=next_cursor, consistency=Consistency.UNSPECIFIED
        )

    def get(
        self, caller: CallerContext, record_ids: tuple[str, ...], *, timeout_seconds: float
    ) -> tuple[CdrRecord, ...]:
        caller = _require_caller(caller)
        if not 1 <= len(record_ids) <= MAX_RECORD_IDS_PER_GET:
            raise ValueError("too many record ids")
        wanted = set(record_ids)
        return tuple(r for r in self._by_case.get(caller.case_id, []) if r.record_id in wanted)

    # ------------------------------------------------------------------ entities (O-6)
    def _entities(self, case_id: str, kinds: tuple[IdentifierType, ...]) -> list[EntitySummary]:
        stats: dict[tuple[str, str], list[Any]] = {}
        for record in self._by_case.get(case_id, []):
            seen = set()
            for party in record.parties:
                for ident in party.identifiers:
                    key = (ident.kind.value, ident.value)
                    if ident.kind not in kinds or key in seen:
                        continue
                    seen.add(key)
                    entry = stats.setdefault(key, [0, record.event_start, record.event_start])
                    entry[0] += 1
                    entry[1] = min(entry[1], record.event_start)
                    entry[2] = max(entry[2], record.event_start)
        raw = [
            {
                "schema_version": "c01.v0",
                "case_id": case_id,
                "kind": kind,
                "value": value,
                "record_count": count,
                "first_seen": first.isoformat(),
                "last_seen": last.isoformat(),
            }
            for (kind, value), (count, first, last) in sorted(stats.items())
        ]
        items, _ = parse_items(EntitySummary, raw)
        return list(items)

    def list_entities(
        self,
        caller: CallerContext,
        kinds: tuple[IdentifierType, ...],
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[EntitySummary]:
        caller = _require_caller(caller)
        material = canonical_json(
            {"case": caller.case_id, "kinds": sorted(k.value for k in kinds), "op": "entities"}
        )
        # Position is an index (never an identifier) - safe because the fixtures are static.
        offset = self._cursors.decode(page.cursor, material) or 0
        if not isinstance(offset, int) or offset < 0:
            raise InvalidCursor("cursor is malformed")
        entities = self._entities(caller.case_id, tuple(kinds))
        chunk = entities[offset : offset + page.limit]
        end = offset + len(chunk)
        next_cursor = self._cursors.encode(material, end) if end < len(entities) else None
        return Page(
            items=tuple(chunk), next_cursor=next_cursor, consistency=Consistency.UNSPECIFIED
        )


def load_sample_records(root: Path = FIXTURE_ROOT) -> tuple[CdrRecord, ...]:
    raw = read_jsonl("cdr_records.jsonl", root)
    records: list[CdrRecord] = []
    for start in range(0, len(raw), 1000):  # validated like any provider answer
        batch, _ = parse_items(CdrRecord, raw[start : start + 1000])
        records.extend(batch)
    return tuple(records)


def build_sample_cdr_source(settings: Settings) -> SampleCdrRecordSource:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY SAMPLE CDR source refused in production")
    return SampleCdrRecordSource(load_sample_records(active_fixture_root()))
