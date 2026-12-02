"""Aggregation queries for frequency, duration and contact analysis.

All queries are built on ``cdr_repository.scoped_cte`` (case-scoped,
parameterised). When a focus number is supplied, direction is evaluated
relative to that number (OUT = the number originated, IN = it received).

Numbers are the canonical ``np-msisdn.v1`` columns (IB-3). Parties without a canonical value
are never counted as a contact or an active number (no identity is inferred for them).
Calendar buckets use the display timezone (Asia/Kathmandu) applied to the UTC instants.
"""

from __future__ import annotations

from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.cdr.repositories.cdr_repository import CdrFilters, scoped_cte


def _rel_cte(f: CdrFilters, focus: str | None) -> tuple[str, list[Any]]:
    cte, params = scoped_cte(f)
    if focus:
        rel = (
            "CASE WHEN direction = 'UNKNOWN' THEN 'UNKNOWN' "
            "WHEN originator = %s THEN 'OUT' WHEN recipient = %s THEN 'IN' ELSE 'UNKNOWN' END"
        )
        rel_params = [focus, focus]
    else:
        rel, rel_params = "direction", []
    return cte + f", rel AS (SELECT scoped.*, {rel} AS rel_direction FROM scoped)", params + rel_params


def _all(conn, sql, params):
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


SERIES_COLS = """
    COUNT(*) AS total,
    COUNT(*) FILTER (WHERE rel_direction = 'IN') AS incoming,
    COUNT(*) FILTER (WHERE rel_direction = 'OUT') AS outgoing,
    COUNT(*) FILTER (WHERE rel_direction = 'UNKNOWN') AS unknown_direction,
    COUNT(*) FILTER (WHERE comm_category = 'CALL') AS calls,
    COUNT(*) FILTER (WHERE comm_category = 'SMS') AS sms,
    COALESCE(SUM(duration_seconds), 0)::bigint AS duration_seconds
"""


def frequency(conn: psycopg.Connection, f: CdrFilters, focus: str | None, tz: str) -> dict[str, Any]:
    cte, params = _rel_cte(f, focus)
    totals = _all(conn, f"""{cte}
        SELECT
            COUNT(*) AS total_records,
            COUNT(*) FILTER (WHERE comm_category = 'CALL' AND rel_direction = 'IN')  AS incoming_calls,
            COUNT(*) FILTER (WHERE comm_category = 'CALL' AND rel_direction = 'OUT') AS outgoing_calls,
            COUNT(*) FILTER (WHERE comm_category = 'CALL' AND rel_direction = 'UNKNOWN') AS calls_unknown_direction,
            COUNT(*) FILTER (WHERE comm_category = 'SMS' AND rel_direction = 'IN')  AS incoming_sms,
            COUNT(*) FILTER (WHERE comm_category = 'SMS' AND rel_direction = 'OUT') AS outgoing_sms,
            COUNT(*) FILTER (WHERE comm_category = 'SMS' AND rel_direction = 'UNKNOWN') AS sms_unknown_direction,
            COUNT(*) FILTER (WHERE comm_category = 'DATA') AS data_records,
            COUNT(*) FILTER (WHERE comm_category = 'UNKNOWN') AS unclassified_records,
            COUNT(*) FILTER (WHERE rel_direction = 'IN')  AS incoming_total,
            COUNT(*) FILTER (WHERE rel_direction = 'OUT') AS outgoing_total,
            COUNT(*) FILTER (WHERE comm_category = 'CALL') AS call_records,
            COUNT(*) FILTER (WHERE comm_category = 'CALL' AND duration_seconds IS NOT NULL) AS calls_with_duration,
            COUNT(*) FILTER (WHERE comm_category = 'CALL' AND duration_seconds IS NULL) AS calls_missing_duration,
            COUNT(*) FILTER (WHERE duration_seconds IS NULL) AS records_missing_duration,
            COALESCE(SUM(duration_seconds) FILTER (WHERE comm_category = 'CALL'), 0)::bigint AS total_call_duration_seconds,
            ROUND(AVG(duration_seconds) FILTER (WHERE comm_category = 'CALL')::numeric, 2) AS average_call_duration_seconds,
            MAX(duration_seconds) FILTER (WHERE comm_category = 'CALL') AS max_call_duration_seconds,
            MIN(duration_seconds) FILTER (WHERE comm_category = 'CALL') AS min_call_duration_seconds,
            PERCENTILE_CONT(0.5) WITHIN GROUP (ORDER BY duration_seconds)
                FILTER (WHERE comm_category = 'CALL' AND duration_seconds IS NOT NULL) AS median_call_duration_seconds,
            MIN(event_timestamp) AS first_record_at, MAX(event_timestamp) AS last_record_at
        FROM rel
    """, params)[0]

    def series(bucket: str) -> list[dict]:
        return _all(conn, f"""{cte}
            SELECT {bucket} AS period, {SERIES_COLS}
            FROM rel GROUP BY 1 ORDER BY 1
        """, params + [tz])

    daily = series("to_char((event_timestamp AT TIME ZONE %s)::date, 'YYYY-MM-DD')")
    weekly = series("to_char(date_trunc('week', event_timestamp AT TIME ZONE %s), 'YYYY-MM-DD')")
    monthly = series("to_char(date_trunc('month', event_timestamp AT TIME ZONE %s), 'YYYY-MM')")
    hourly = _all(conn, f"""{cte}
        SELECT EXTRACT(HOUR FROM event_timestamp AT TIME ZONE %s)::int AS hour, COUNT(*) AS total
        FROM rel GROUP BY 1 ORDER BY 1
    """, params + [tz])
    weekday = _all(conn, f"""{cte}
        SELECT EXTRACT(ISODOW FROM event_timestamp AT TIME ZONE %s)::int AS isodow, COUNT(*) AS total
        FROM rel GROUP BY 1 ORDER BY 1
    """, params + [tz])
    return {"totals": totals, "daily": daily, "weekly": weekly, "monthly": monthly,
            "hourly": hourly, "weekday": weekday}


def top_contacts_of(conn: psycopg.Connection, f: CdrFilters, focus: str, limit: int, max_ids: int) -> list[dict]:
    """Counterparties of ``focus`` ranked by number of records."""
    cte, params = _rel_cte(f, focus)
    return _all(conn, f"""{cte}
        SELECT CASE WHEN a_party_canonical = %s THEN b_party_canonical ELSE a_party_canonical END AS contact_number,
               ARRAY_AGG(DISTINCT CASE WHEN a_party_canonical = %s THEN b_party ELSE a_party END) AS raw_values,
               COUNT(*) FILTER (WHERE rel_direction = 'IN') AS incoming_count,
               COUNT(*) FILTER (WHERE rel_direction = 'OUT') AS outgoing_count,
               COUNT(*) FILTER (WHERE rel_direction = 'UNKNOWN') AS unknown_direction_count,
               COUNT(*) AS total_count,
               COUNT(*) FILTER (WHERE comm_category = 'CALL') AS call_count,
               COUNT(*) FILTER (WHERE comm_category = 'SMS') AS sms_count,
               COALESCE(SUM(duration_seconds), 0)::bigint AS total_duration_seconds,
               MIN(event_timestamp) AS first_observed, MAX(event_timestamp) AS last_observed,
               (ARRAY_AGG(record_id ORDER BY event_timestamp, record_id))[1:%s] AS supporting_record_ids
        FROM rel
        WHERE (a_party_canonical = %s OR b_party_canonical = %s) AND a_party_canonical <> b_party_canonical
        GROUP BY 1
        ORDER BY total_count DESC, total_duration_seconds DESC, contact_number
        LIMIT %s
    """, params + [focus, focus, max_ids, focus, focus, limit])


def most_active_numbers(conn: psycopg.Connection, f: CdrFilters, limit: int, max_ids: int) -> list[dict]:
    """Numbers with the most records in the case (either side), direction relative to the number."""
    cte, params = scoped_cte(f)
    return _all(conn, f"""{cte},
        sides AS (
            SELECT a_party_canonical AS n, a_party AS raw, record_id, event_timestamp, duration_seconds, comm_category,
                   CASE WHEN direction = 'UNKNOWN' THEN 'UNKNOWN' WHEN originator = a_party_canonical THEN 'OUT' ELSE 'IN' END AS d
            FROM scoped WHERE a_party_canonical IS NOT NULL
            UNION ALL
            SELECT b_party_canonical, b_party, record_id, event_timestamp, duration_seconds, comm_category,
                   CASE WHEN direction = 'UNKNOWN' THEN 'UNKNOWN' WHEN originator = b_party_canonical THEN 'OUT' ELSE 'IN' END
            FROM scoped WHERE b_party_canonical IS NOT NULL
                          AND b_party_canonical IS DISTINCT FROM a_party_canonical
        )
        SELECT n AS contact_number, ARRAY_AGG(DISTINCT raw) AS raw_values,
               COUNT(*) FILTER (WHERE d = 'IN') AS incoming_count,
               COUNT(*) FILTER (WHERE d = 'OUT') AS outgoing_count,
               COUNT(*) FILTER (WHERE d = 'UNKNOWN') AS unknown_direction_count,
               COUNT(*) AS total_count,
               COUNT(*) FILTER (WHERE comm_category = 'CALL') AS call_count,
               COUNT(*) FILTER (WHERE comm_category = 'SMS') AS sms_count,
               COALESCE(SUM(duration_seconds), 0)::bigint AS total_duration_seconds,
               MIN(event_timestamp) AS first_observed, MAX(event_timestamp) AS last_observed,
               (ARRAY_AGG(record_id ORDER BY event_timestamp, record_id))[1:%s] AS supporting_record_ids
        FROM sides GROUP BY n
        ORDER BY total_count DESC, total_duration_seconds DESC, contact_number
        LIMIT %s
    """, params + [max_ids, limit])


def contacts_for_subscribers(
    conn: psycopg.Connection, f: CdrFilters, subscribers: list[str], max_ids: int
) -> list[dict]:
    """Per (subscriber, contact) aggregates for the common-contacts comparison."""
    cte, params = scoped_cte(f)
    return _all(conn, f"""{cte},
        sides AS (
            SELECT a_party_canonical AS subscriber, b_party_canonical AS contact, record_id, event_timestamp,
                   duration_seconds, direction, originator
            FROM scoped WHERE a_party_canonical = ANY(%s) AND b_party_canonical IS NOT NULL
            UNION ALL
            SELECT b_party_canonical, a_party_canonical, record_id, event_timestamp, duration_seconds, direction, originator
            FROM scoped WHERE b_party_canonical = ANY(%s) AND a_party_canonical IS NOT NULL
                          AND a_party_canonical <> b_party_canonical
        )
        SELECT subscriber, contact,
               COUNT(*) AS count,
               COUNT(*) FILTER (WHERE direction <> 'UNKNOWN' AND originator = contact) AS incoming,
               COUNT(*) FILTER (WHERE direction <> 'UNKNOWN' AND originator = subscriber) AS outgoing,
               COUNT(*) FILTER (WHERE direction = 'UNKNOWN') AS unknown_direction,
               COALESCE(SUM(duration_seconds), 0)::bigint AS total_duration_seconds,
               MIN(event_timestamp) AS first_observed, MAX(event_timestamp) AS last_observed,
               (ARRAY_AGG(record_id ORDER BY event_timestamp, record_id))[1:%s] AS record_ids
        FROM sides WHERE subscriber <> contact
        GROUP BY subscriber, contact
    """, params + [subscribers, subscribers, max_ids])
