"""Analyst labels (suspect / associate / person of interest) as an append-only event log.

The current label of a number is its latest event; a NULL label is a cleared label. Nothing is updated or deleted,
so every change stays visible in the history. The rows live in the audit store (see ``app.cdr.db.audit_store``): the shared
audit database in ``CDR_SOURCE=c01_view`` mode (never Developer 1's database), the request database otherwise.
"""

from typing import Any

import psycopg
from psycopg.rows import dict_row

LABELS = ("suspect", "associate", "person_of_interest")


def insert_event(
    conn: psycopg.Connection, *, case_id: str, number: str, label: str | None, note: str | None,
    set_by: str, auth_mode: str,
) -> dict[str, Any]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            INSERT INTO number_label_events (case_id, number, label, note, set_by, auth_mode)
            VALUES (%s, %s, %s, %s, %s, %s)
            RETURNING label_event_id, occurred_at, case_id, number, label, note, set_by
            """,
            (case_id, number, label, note, set_by, auth_mode),
        )
        return cur.fetchone()


def current_labels(conn: psycopg.Connection, case_id: str, numbers: list[str] | None = None) -> dict[str, dict[str, Any]]:
    """Latest label per number (cleared labels are left out). ``numbers`` limits the lookup."""
    if numbers is not None and not numbers:
        return {}
    extra = ""
    params: list[Any] = [case_id]
    if numbers is not None:
        extra = "AND number = ANY(%s)"
        params.append(list(numbers))
    sql = f"""
        SELECT DISTINCT ON (number) number, label, note, set_by, occurred_at, label_event_id
        FROM number_label_events
        WHERE case_id = %s {extra}
        ORDER BY number, label_event_id DESC
    """  # noqa: S608 - only the fixed AND clause is interpolated; every value is a bound parameter
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        rows = cur.fetchall()
    return {r["number"]: r for r in rows if r["label"] is not None}


def history(conn: psycopg.Connection, case_id: str, number: str, limit: int) -> list[dict[str, Any]]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(
            """
            SELECT label_event_id, occurred_at, number, label, note, set_by
            FROM number_label_events WHERE case_id = %s AND number = %s
            ORDER BY label_event_id DESC LIMIT %s
            """,
            (case_id, number, limit),
        )
        return cur.fetchall()
