"""Read-only PostgreSQL ``D1RowProvider`` for Developer 1's ``c01.v1`` view (S5-C).

Enabled ONLY by explicit configuration (``D3_D1_VIEW_ENABLED=true`` plus
``D3_D1_DATABASE_URL``; see ``app.cdr.integrations.loader``). Nothing connects at import or
construction time. Properties, all checked DB-free by ``tests/unit/test_d1_pg_provider.py``:

* every statement selects an explicit column list from ``cdr_contract.cdr_records_v1`` only
  and filters on ``case_id`` (a bound parameter; an empty or oversized case id is refused
  before any connection is opened); there is no query without that filter;
* the connection is read-only (``default_transaction_read_only`` plus
  ``connection.read_only``), has a statement timeout, is closed after each call and is never
  committed;
* ``schema_version`` is NOT filtered in SQL: the mapper (``d1_mapping``) accepts ``c01.v1``
  only and fails the call on any other version instead of hiding such rows;
* rows without a UTC start and ``out_of_range`` rows are returned so the adapter can exclude
  and COUNT them with the fixed reason names (``excluded.time_unknown``,
  ``excluded.out_of_range``);
* errors surface as ``SourceUnavailable`` / ``SourceTimeout`` with a fixed message: the
  connection string, SQL text, parameters and driver messages never leave this module.

D1 must apply migrations ``b7c4d2e9f1a3`` and ``c3a91f5d7e20`` and a DBA must create a login
that is a member of ``cdr_contract_reader`` before this provider can return data.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable, Mapping, Sequence
from typing import Any

import psycopg
from pydantic import SecretStr

from app.cdr.integrations.adapters.d1_mapping import MAX_ROWS_PER_CALL
from app.cdr.integrations.sources import SourceTimeout, SourceUnavailable

VIEW_NAME = "cdr_contract.cdr_records_v1"
CONTRACT_VERSION = "c01.v1"
MAX_CASE_ID_LENGTH = 200  # CaseId limit of the contract
MAX_IDS_PER_QUERY = 500

# The exact c01.v1 columns (CONTRACT_MATRIX section 2); never ``SELECT *``.
VIEW_COLUMNS: tuple[str, ...] = (
    "schema_version", "record_id", "source_record_ref", "case_id", "import_id",
    "source_file_id", "source_row_number", "source_file_name", "record_fingerprint",
    "ingested_at", "event_start_utc", "event_start_local", "event_start_offset_minutes",
    "event_start_tz_source", "event_end_utc", "duration_seconds", "call_type_raw",
    "direction", "service_type", "a_party", "b_party", "a_party_raw", "b_party_raw",
    "msisdn_rule_version", "imei", "imsi", "cell_raw", "area_code_raw", "mcc", "mnc",
    "network_type_raw", "network_generation", "operator_raw", "cell_attribution",
    "date_range_status",
)
# Constants only (fixed column list and view name); all values are bound parameters.
_SELECT = f"SELECT {', '.join(VIEW_COLUMNS)} FROM {VIEW_NAME}"  # noqa: S608
_ORDER = "ORDER BY event_start_utc NULLS FIRST, record_id"

ROWS_FOR_CASE_SQL = (
    f"{_SELECT} WHERE case_id = %(case_id)s {_ORDER} LIMIT %(row_limit)s"
)
ROWS_BY_IDS_SQL = (
    f"{_SELECT} WHERE case_id = %(case_id)s AND record_id = ANY(%(record_ids)s::uuid[]) {_ORDER}"
)

_SCHEME = re.compile(r"^postgres(?:ql)?(?:\+psycopg)?://", re.IGNORECASE)

ConnectFn = Callable[..., Any]


def _check_case_id(case_id: object) -> str:
    if not isinstance(case_id, str) or not 1 <= len(case_id) <= MAX_CASE_ID_LENGTH:
        raise ValueError("a case id of 1-200 characters is required for every query")
    return case_id


def _uuid_list(record_ids: Sequence[str]) -> list[uuid.UUID]:
    """Record ids that are valid UUIDs (anything else cannot exist in the D1 view)."""
    if len(record_ids) > MAX_IDS_PER_QUERY:
        raise ValueError("too many record ids")
    found: list[uuid.UUID] = []
    for value in record_ids:
        try:
            found.append(uuid.UUID(str(value)))
        except ValueError:
            continue
    return found


class PostgresD1RowProvider:
    """``D1RowProvider`` over a short-lived read-only psycopg connection per call."""

    def __init__(self, database_url: SecretStr, *, connect: ConnectFn | None = None) -> None:
        url = database_url.get_secret_value() if isinstance(database_url, SecretStr) else ""
        if not _SCHEME.match(url):
            raise ValueError("the D1 view database URL must be a postgresql:// URL")
        self._url = database_url
        self._connect = connect or psycopg.connect

    def __repr__(self) -> str:  # never show the URL
        return "PostgresD1RowProvider()"

    # ------------------------------------------------------------------ protocol
    def rows_for_case(
        self, case_id: str, *, timeout_seconds: float
    ) -> list[Mapping[str, Any]]:
        params = {"case_id": _check_case_id(case_id), "row_limit": MAX_ROWS_PER_CALL + 1}
        return self._run(ROWS_FOR_CASE_SQL, params, timeout_seconds)

    def rows_by_ids(
        self, case_id: str, record_ids: tuple[str, ...], *, timeout_seconds: float
    ) -> list[Mapping[str, Any]]:
        params = {"case_id": _check_case_id(case_id), "record_ids": _uuid_list(record_ids)}
        if not params["record_ids"]:
            return []
        return self._run(ROWS_BY_IDS_SQL, params, timeout_seconds)

    # ------------------------------------------------------------------ execution
    def _run(
        self, sql: str, params: dict[str, Any], timeout_seconds: float
    ) -> list[Mapping[str, Any]]:
        millis = max(1, int(timeout_seconds * 1000))
        conn = None
        try:
            conn = self._connect(
                self._url.get_secret_value(),
                connect_timeout=max(1, int(timeout_seconds)),
                application_name="d3-c01v1-reader",
                options=(
                    "-c default_transaction_read_only=on "
                    f"-c statement_timeout={millis} "
                    f"-c idle_in_transaction_session_timeout={millis}"
                ),
            )
            conn.read_only = True
            with conn.cursor() as cur:
                cur.execute(sql, params)
                names = [column.name for column in cur.description]
                rows = [dict(zip(names, record, strict=True)) for record in cur.fetchall()]
            return rows
        except psycopg.errors.QueryCanceled:
            raise SourceTimeout("the CDR view did not answer in time") from None
        except psycopg.Error:
            raise SourceUnavailable("the CDR view is unavailable") from None
        finally:
            if conn is not None:
                try:
                    conn.rollback()  # read-only: never commit
                finally:
                    conn.close()


def build_postgres_d1_row_provider(
    database_url: SecretStr, *, connect: ConnectFn | None = None
) -> PostgresD1RowProvider:
    return PostgresD1RowProvider(database_url, connect=connect)
