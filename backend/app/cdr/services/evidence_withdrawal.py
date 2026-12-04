"""Withdrawal of an imported evidence item that is not required (for example a file that was replaced by a new upload).

The item is NOT erased: the original record, its custody chain and its integrity history stay in the database, because they are
append-only records. A withdrawal is one more permanent, attributed record (who, when, why). A withdrawn item is left out of the
evidence list of the case and therefore out of "Verify all" and the case's integrity banner.

Table created on first use (``CREATE TABLE IF NOT EXISTS``) with a trigger that refuses UPDATE / DELETE, like the evidence copy.
"""

from __future__ import annotations

import logging
import threading
import uuid

from sqlalchemy import text

logger = logging.getLogger("cdr.evidence_withdrawal")

_DDL = (
    """
    CREATE TABLE IF NOT EXISTS evidence_withdrawal (
        source_file_id UUID PRIMARY KEY,
        case_id        TEXT        NOT NULL,
        reason         TEXT        NOT NULL CHECK (length(btrim(reason)) >= 5),
        withdrawn_by   TEXT        NOT NULL,
        withdrawn_at   TIMESTAMPTZ NOT NULL DEFAULT now()
    )
    """,
    """
    CREATE OR REPLACE FUNCTION evidence_withdrawal_reject_change() RETURNS trigger AS $$
    BEGIN
        RAISE EXCEPTION 'withdrawal records are permanent (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
    END;
    $$ LANGUAGE plpgsql
    """,
    "DROP TRIGGER IF EXISTS trg_evidence_withdrawal_permanent ON evidence_withdrawal",
    """CREATE TRIGGER trg_evidence_withdrawal_permanent BEFORE UPDATE OR DELETE ON evidence_withdrawal
       FOR EACH ROW EXECUTE FUNCTION evidence_withdrawal_reject_change()""",
)

_lock = threading.Lock()
_ready = False


def _engine():
    from app.cdr.db.session import get_engine

    return get_engine()


def ensure_tables() -> None:
    global _ready
    if _ready:
        return
    with _lock:
        if _ready:
            return
        with _engine().begin() as conn:
            # A table that already exists needs no DDL (a login that does not own the schema may not run it).
            if not conn.execute(text("SELECT to_regclass('evidence_withdrawal') IS NOT NULL")).scalar():
                conn.execute(text("SELECT pg_advisory_xact_lock(hashtext('evidence_withdrawal_ddl'))"))
                for statement in _DDL:
                    conn.execute(text(statement))
        _ready = True


def withdraw(source_file_id: uuid.UUID, case_id: str, reason: str, by: str) -> None:
    ensure_tables()
    with _engine().begin() as conn:
        conn.execute(text(
            "INSERT INTO evidence_withdrawal (source_file_id, case_id, reason, withdrawn_by) "
            "VALUES (:i, :c, :r, :b) ON CONFLICT (source_file_id) DO NOTHING"),
            {"i": source_file_id, "c": case_id, "r": reason.strip(), "b": by})


def withdrawn_among(source_file_ids: list[uuid.UUID]) -> list[dict]:
    """Which of the given files are withdrawn (with who / when / why)."""
    if not source_file_ids:
        return []
    ensure_tables()
    with _engine().connect() as conn:
        rows = conn.execute(text(
            "SELECT source_file_id, case_id, reason, withdrawn_by, withdrawn_at FROM evidence_withdrawal "
            "WHERE source_file_id = ANY(:ids)"), {"ids": source_file_ids}).all()
    return [{"source_file_id": str(r.source_file_id), "case_id": r.case_id, "reason": r.reason,
             "withdrawn_by": r.withdrawn_by, "withdrawn_at": r.withdrawn_at.isoformat()} for r in rows]
