import json
from typing import Any

import psycopg
from psycopg.rows import dict_row


def insert_event(
    conn: psycopg.Connection,
    *,
    analyst_id: str,
    auth_mode: str,
    case_id: str | None,
    action_type: str,
    resource: str,
    parameters: dict[str, Any],
    result_count: int | None,
    outcome: str,
    client_ip: str | None,
) -> int:
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO audit_events
                (analyst_id, auth_mode, case_id, action_type, resource,
                 parameters, result_count, outcome, client_ip)
            VALUES (%s, %s, %s, %s, %s, %s::jsonb, %s, %s, %s)
            RETURNING event_id
            """,
            (
                analyst_id, auth_mode, case_id, action_type, resource,
                json.dumps(parameters, default=str), result_count, outcome, client_ip,
            ),
        )
        return cur.fetchone()[0]


def list_events(
    conn: psycopg.Connection, case_id: str, limit: int, offset: int
) -> tuple[list[dict], int]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute("SELECT COUNT(*) AS n FROM audit_events WHERE case_id = %s", (case_id,))
        total = cur.fetchone()["n"]
        cur.execute(
            """
            SELECT event_id, occurred_at, analyst_id, auth_mode, case_id, action_type,
                   resource, parameters, result_count, outcome
            FROM audit_events WHERE case_id = %s
            ORDER BY occurred_at DESC, event_id DESC
            LIMIT %s OFFSET %s
            """,
            (case_id, limit, offset),
        )
        return cur.fetchall(), total


def count_case_actions(conn: psycopg.Connection, case_id: str, action_type: str) -> int:
    """How many events of one kind the case has (used to number its reports)."""
    with conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM audit_events WHERE case_id = %s AND action_type = %s", (case_id, action_type))
        return int(cur.fetchone()[0])
