"""D2-01 / D2-03 – advanced CDR search and record access."""

from __future__ import annotations

import math
from typing import Any

import psycopg

from app.cdr.integrations.geo import GeoQuery, GeoSearchProvider
from app.cdr.repositories import cdr_repository as repo
from app.cdr.repositories.cdr_repository import CdrFilters


LEGACY_RULE_VERSION = "np-msisdn.v1"  # rows of the legacy table (generated Nepal columns)


class NotFoundError(LookupError):
    pass


def to_api_record(row: dict[str, Any]) -> dict[str, Any]:
    """API record. ``a_party`` / ``b_party`` are the ORIGINAL recorded values (display);
    ``*_canonical`` are the canonical values used for matching (None when not canonical) and
    ``msisdn_rule_version`` is the rule of THAT row: Developer 1's value in ``c01_view`` mode
    (a result may mix np-msisdn.v1 and in-msisdn.v1 rows; None when D1 evaluated no number),
    np-msisdn.v1 for the legacy table. It is never a hard-coded constant."""
    out = dict(row)
    out["msisdn_rule_version"] = row.get("msisdn_rule_version", LEGACY_RULE_VERSION)
    # legacy aliases (original contract)
    out["timestamp"] = out["start_timestamp"]
    out["tower_id"] = out.get("cell_id")
    out["operator"] = out.get("source_operator")
    return out


def apply_geo(
    filters: CdrFilters, geo: GeoQuery, provider: GeoSearchProvider
) -> dict[str, Any] | None:
    """Resolve a geographic filter to cell ids via Developer 3. Raises
    GeoUnavailableError when the integration is not available."""
    if geo.is_empty():
        return None
    geo.as_params()  # validate before calling out
    cell_ids = provider.resolve_cell_ids(filters.case_id, geo)
    filters.cell_ids = cell_ids
    return {"provider": provider.name, "resolved_cell_count": len(cell_ids), "query": geo.as_params()}


def search(
    conn: psycopg.Connection,
    filters: CdrFilters,
    *,
    page: int,
    page_size: int,
    sort_by: str,
    sort_order: str,
) -> dict[str, Any]:
    if sort_by not in repo.SORT_COLUMNS:
        raise ValueError(f"sort_by must be one of: {', '.join(sorted(repo.SORT_COLUMNS))}")
    offset = (page - 1) * page_size
    rows, total = repo.search_records(
        conn, filters, sort_by=sort_by, sort_order=sort_order, limit=page_size, offset=offset
    )
    items = [to_api_record(r) for r in rows]
    return {
        "items": items,
        "total": total,
        "page": page,
        "page_size": page_size,
        "total_pages": math.ceil(total / page_size) if total else 0,
        "sort_by": sort_by,
        "sort_order": sort_order.lower(),
        "count": len(items),
        "limit": page_size,
        "offset": offset,
        "records": items,
    }


def export_rows(conn: psycopg.Connection, filters: CdrFilters, sort_by: str, sort_order: str, max_rows: int):
    rows, total = repo.search_records(
        conn, filters, sort_by=sort_by, sort_order=sort_order, limit=max_rows, offset=0
    )
    return [to_api_record(r) for r in rows], total


def get_record(conn: psycopg.Connection, case_id: str, record_id: str) -> dict[str, Any]:
    row = repo.get_record(conn, case_id, record_id)
    if row is None:
        raise NotFoundError("Record not found in this case.")
    return to_api_record(row)
