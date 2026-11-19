"""``CdrSource`` swap point (ARCHITECTURE §14.4, §8).

Stage 1 reads CDRs imported into this module (``cdr_record``). Later the CDR module (Module 2) is
queried through an adapter with the same contract: the **served-side** events of one subscriber
identifier in a time range, normalised to the dict shape below.

Served side: a CDR row belongs to the subscriber it was produced for (``a_msisdn`` / ``imsi`` /
``imei`` = calling party for MO, called party for MT). The other party is ``b_number``. Matching only
the served side means a call between two operator subscribers is counted once per subscriber (its
MO record for one, its MT record for the other), never twice for the same subscriber.
"""
from __future__ import annotations

from datetime import datetime
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.engine import Connection

SERVED_COLUMN = {"msisdn": "a_msisdn", "imsi": "imsi", "imei": "imei"}


class CdrSource(Protocol):
    def served_events(self, conn: Connection, key: str, value: str, time_from: datetime, time_to: datetime,
                      operator_id: int | None = None) -> list[dict]:
        """Events with keys: id, operator, record_type, direction, a_msisdn, b_number, imsi, imei,
        start_time (tz-aware), duration_s, lac, cell_id, ingest_batch_id, source_record_ref;
        ordered by (start_time, id); ``start_time`` in ``[time_from, time_to)``."""
        ...


class LocalCdrTable:
    """CDRs imported into this module (SEC-04 ``cdr_csv`` parser → ``cdr_record``)."""

    def served_events(self, conn: Connection, key: str, value: str, time_from: datetime, time_to: datetime,
                      operator_id: int | None = None) -> list[dict]:
        col = SERVED_COLUMN[key]
        op = "AND c.operator_id = :op" if operator_id is not None else ""
        rows = conn.execute(text(f"""
            SELECT c.id, o.code AS operator, c.record_type, c.direction, c.a_msisdn, c.b_number, c.imsi, c.imei,
                   c.start_time, c.duration_s, c.lac, c.cell_id, c.ingest_batch_id, c.source_record_ref
              FROM cdr_record c JOIN operators o ON o.id = c.operator_id
             WHERE c.{col} = :v AND c.start_time >= :lo AND c.start_time < :hi {op}
             ORDER BY c.start_time, c.id"""), {"v": value, "lo": time_from, "hi": time_to, "op": operator_id}).all()
        return [{**dict(r._mapping), "id": str(r.id), "ingest_batch_id": str(r.ingest_batch_id)} for r in rows]


DEFAULT_SOURCE: CdrSource = LocalCdrTable()
