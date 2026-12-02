"""DEV-ONLY ``FindingSource`` (C-07, PROPOSED) over the SYNTHETIC SAMPLE-D3-v1 fixtures.

Port ``finding_source``, adapter key ``dev_sample``. Findings of the caller's case only,
sorted by (created_at, finding_id); query-bound cursors without identifiers; a finding of
another case is reported as not found. Paging consistency (O-9) is PENDING -> UNSPECIFIED.
Refused in production.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC
from pathlib import Path

from app.cdr.core.location_config import Settings
from app.cdr.domain.hashing import canonical_json
from app.cdr.integrations.models import Finding, FindingQuery, parse_items
from app.cdr.integrations.sources import (
    MAX_PAGE_LIMIT,
    CallerContext,
    CallerContextError,
    Consistency,
    Page,
    PageRequest,
    SourceCapabilities,
    SourceNotFound,
)
from app.cdr.integrations.sample_adapters.cdr_source import SampleCursors
from app.cdr.integrations.sample_adapters.sample_data import FIXTURE_ROOT, read_jsonl

FILTERS = frozenset({"analysis_types", "created_range"})


def _require_caller(caller: object) -> CallerContext:
    if not isinstance(caller, CallerContext):
        raise CallerContextError("a CallerContext is required")
    return caller


def _sort_key(finding: Finding) -> tuple[str, str]:
    return (finding.created_at.astimezone(UTC).isoformat(), finding.finding_id)


class SampleFindingSource:
    def __init__(self, findings: tuple[Finding, ...]) -> None:
        by_case: dict[str, list[Finding]] = defaultdict(list)
        for finding in findings:
            by_case[finding.case_id].append(finding)
        self._by_case = {case: sorted(items, key=_sort_key) for case, items in by_case.items()}
        self._cursors = SampleCursors()

    def capabilities(self) -> SourceCapabilities:
        return SourceCapabilities(
            max_page_size=MAX_PAGE_LIMIT, filters=FILTERS, consistency=Consistency.UNSPECIFIED
        )

    @staticmethod
    def _matches(finding: Finding, query: FindingQuery) -> bool:
        if query.analysis_types is not None and finding.analysis_type not in query.analysis_types:
            return False
        if query.created_from is not None and finding.created_at < query.created_from:
            return False
        return not (query.created_to is not None and finding.created_at >= query.created_to)

    def query(
        self,
        caller: CallerContext,
        query: FindingQuery,
        page: PageRequest,
        *,
        timeout_seconds: float,
    ) -> Page[Finding]:
        caller = _require_caller(caller)
        material = canonical_json(
            {"case": caller.case_id, "q": query.model_dump(mode="json"), "op": "findings"}
        )
        after = self._cursors.decode(page.cursor, material)
        after_key = tuple(after) if after is not None else None
        selected: list[Finding] = []
        has_more = False
        for finding in self._by_case.get(caller.case_id, []):
            if after_key is not None and _sort_key(finding) <= after_key:
                continue
            if not self._matches(finding, query):
                continue
            if len(selected) == page.limit:
                has_more = True
                break
            selected.append(finding)
        next_cursor = (
            self._cursors.encode(material, list(_sort_key(selected[-1])))
            if has_more and selected
            else None
        )
        return Page(
            items=tuple(selected), next_cursor=next_cursor, consistency=Consistency.UNSPECIFIED
        )

    def get(self, caller: CallerContext, finding_id: str, *, timeout_seconds: float) -> Finding:
        caller = _require_caller(caller)
        for finding in self._by_case.get(caller.case_id, []):
            if finding.finding_id == finding_id:
                return finding
        raise SourceNotFound()  # unknown or another case: existence is not revealed


def load_sample_findings(root: Path = FIXTURE_ROOT) -> tuple[Finding, ...]:
    findings, _ = parse_items(Finding, read_jsonl("findings.jsonl", root))
    return findings


def build_sample_finding_source(settings: Settings) -> SampleFindingSource:
    """Factory used by ``app.cdr.integrations.loader``. Refused in production."""
    if settings.is_production:
        raise RuntimeError("DEV-ONLY SAMPLE finding source refused in production")
    return SampleFindingSource(load_sample_findings())
