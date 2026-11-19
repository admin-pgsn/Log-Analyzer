"""RecordSink (ARCHITECTURE §14.4 swap point): Stage 1 writes batches with PostgreSQL COPY.

The sink writes inside the caller's transaction and never commits. Before rows for ``ipdr_flow``
are copied, the day partitions they need are created with ``ipdr_ensure_flow_partition`` (which
the app role may execute; SEC-02). Values are passed as Python objects; psycopg adapts them.
"""
from __future__ import annotations

from collections.abc import Sequence
from typing import Protocol

import psycopg
from psycopg.types.json import Jsonb

TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "ipdr_flow": (
        "operator_id", "source_type", "session_start", "session_end", "subscriber_ip", "subscriber_port",
        "nat_public_ip", "nat_public_port", "dst_ip", "dst_port", "dst_domain", "domain_source", "protocol",
        "bytes_up", "bytes_down", "packets_up", "packets_down", "sampling_rate", "msisdn", "imsi", "imei", "imeisv",
        "attribution", "attribution_ref", "session_type", "apn", "rat_type", "cell_id", "ingest_batch_id",
        "source_record_ref",
    ),
    "nat_translation": (
        "operator_id", "nat_device", "realm", "private_ip", "private_port", "public_ip", "port_start", "port_end",
        "protocol", "alloc_start", "alloc_end", "event_kind", "ingest_batch_id", "source_record_ref",
    ),
    "aaa_session": (
        "operator_id", "realm", "framed_ip", "msisdn", "imsi", "imei", "imeisv", "session_id", "nas_ip",
        "acct_start", "acct_stop", "last_interim", "rat_type", "cell_id", "ingest_batch_id", "source_record_ref",
    ),
    "cdr_record": (
        "operator_id", "record_type", "direction", "a_msisdn", "b_number", "imsi", "imei", "start_time",
        "duration_s", "cell_id", "lac", "ingest_batch_id", "source_record_ref",
    ),
    # 0019_case_workbook: case workbook tables.
    "subscriber_profile": (
        "operator_id", "msisdn", "imsi", "imei", "full_name", "address", "city", "state", "pincode", "email",
        "alt_msisdn", "id_document", "connection_type", "activation_date", "device_model", "ingest_batch_id",
        "source_record_ref",
    ),
    "cell_site": (
        "operator_id", "cell_id", "site_id", "site_name", "latitude", "longitude", "azimuth", "coverage_m", "city",
        "state", "address", "rat", "ingest_batch_id", "source_record_ref",
    ),
    "device_artefact": (
        "operator_id", "msisdn", "imsi", "imei", "observed_at", "artefact_type", "url", "host", "title", "source",
        "note", "ingest_batch_id", "source_record_ref",
    ),
    "ingest_rejects": ("batch_id","source_record_ref", "reason_code", "reason_detail", "raw_excerpt"),
    "flow_template": (
        "operator_id", "protocol", "exporter_ip", "domain_id", "template_id", "is_options", "fields", "received_at",
        "ingest_batch_id", "source_record_ref",
    ),
}
JSON_COLUMNS = {"flow_template": {"fields"}}


class RecordSink(Protocol):
    def write_batch(self, table: str, rows: Sequence[dict]) -> int:
        ...


class PostgresCopySink:
    def __init__(self, conn: psycopg.Connection):
        self._conn = conn
        self._partitions: set = set()

    def write_batch(self, table: str, rows: Sequence[dict]) -> int:
        if not rows:
            return 0
        columns = TABLE_COLUMNS[table]   # KeyError for unknown tables: never interpolate untrusted names
        if table == "ipdr_flow":
            self._ensure_partitions({r["session_start"].date() for r in rows})
        json_cols = JSON_COLUMNS.get(table, set())
        with self._conn.cursor() as cur:
            with cur.copy(f"COPY {table} ({', '.join(columns)}) FROM STDIN") as copy:
                for r in rows:
                    copy.write_row(tuple(Jsonb(r[c]) if c in json_cols else r[c] for c in columns))
        return len(rows)

    def _ensure_partitions(self, days: set) -> None:
        with self._conn.cursor() as cur:
            for day in sorted(days - self._partitions):
                cur.execute("SELECT ipdr_ensure_flow_partition(%s)", (day,))
                self._partitions.add(day)
