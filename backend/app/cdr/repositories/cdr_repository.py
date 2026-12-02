"""Case-scoped SQL access to ``cdr_records``.

Every search/analytics query is built on :func:`scoped_cte`, which ALWAYS
filters on ``case_id`` and only ever interpolates code constants into SQL –
all user input travels as bound parameters.

Direction model (documented in documentation/database-schema.md)
-----------------------------------------------------------------
* ``a_party`` is the served subscriber of the record – the IMEI/IMSI/cell
  columns describe the a-party's device and network attachment.
* ``call_type`` describes the event from the a-party's point of view.
  OUTGOING-type values => a_party originated, INCOMING-type => b_party
  originated. Anything else (e.g. plain ``SMS``) has an UNKNOWN direction and
  is shown "as recorded" (a_party -> b_party) with ``direction_known=false``.

Phone numbers (IB-3, OPEN-02): every number comparison uses the canonical columns
``a_party_canonical`` / ``b_party_canonical`` (legacy table: rule ``np-msisdn.v1``, migration
003; ``c01_view``: Developer 1's canonical columns, each row carrying its own
``msisdn_rule_version``, so one result may mix ``np-msisdn.v1`` and ``in-msisdn.v1`` rows).
What the analyst types is normalised under the selected rule (``CdrFilters.msisdn_rule``, else
the active rule of the settings; see ``app/utils/msisdn.py``). A record
whose party has no canonical value is never matched by identity, never grouped with other
non-canonical parties and never becomes a graph node; ``a_party`` / ``b_party`` stay the
original display values. Times: ``event_timestamp`` (UTC instant) is authoritative.

Record source (S5-B): ``CDR_SOURCE=legacy_table`` (default; Developer 2's own ``cdr_records``
table, legacy / development-only) or ``CDR_SOURCE=c01_view`` (Developer 1's read-only
``cdr_contract.cdr_records_v1`` view, contract ``c01.v1``). In view mode the view is wrapped in
a subquery aliased ``r`` that exposes Developer 2's column names, so the queries below are
unchanged; see :data:`VIEW_RELATION_SQL` for the field mapping. Rows with a NULL UTC start or
``date_range_status = 'out_of_range'`` are excluded (never guessed) and can be counted with
:func:`view_exclusion_counts`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import psycopg
from psycopg.rows import dict_row

from app.cdr.core.analytics_config import get_settings
from app.cdr.utils.msisdn import canonical_msisdn, partial_number_pattern

SOURCE_LEGACY = "legacy_table"
SOURCE_VIEW = "c01_view"
SOURCES = (SOURCE_LEGACY, SOURCE_VIEW)
CONTRACT_VERSION = "c01.v1"
VIEW_NAME = "cdr_contract.cdr_records_v1"  # Developer 1 owns it; Developer 2 only SELECTs

# c01.v1 view -> Developer 2 record columns (CONTRACT_MATRIX section 3). No placeholders: all
# user input is bound as parameters by the callers. record_id and the UUID ids are cast to text.
VIEW_RELATION_SQL = f"""(
    SELECT v.record_id::text AS record_id, v.case_id, v.import_id::text AS import_id,
           COALESCE(v.a_party_raw, '') AS a_party, COALESCE(v.b_party_raw, '') AS b_party,
           v.a_party AS a_party_canonical, v.b_party AS b_party_canonical,
           v.msisdn_rule_version AS msisdn_rule_version,
           v.event_start_utc AS event_timestamp, v.event_end_utc AS end_timestamp,
           v.duration_seconds, v.call_type_raw AS call_type, v.imei, v.imsi,
           v.cell_raw AS tower_id, v.area_code_raw AS lac, v.network_type_raw AS network_type,
           v.operator_raw AS operator_name, v.source_file_name AS source_file,
           v.source_file_id::text AS source_file_id, v.source_row_number,
           v.source_record_ref, v.direction AS d1_direction, v.service_type AS d1_service_type,
           NULL::jsonb AS source_row, v.ingested_at AS created_at
    FROM {VIEW_NAME} v
    WHERE v.schema_version = '{CONTRACT_VERSION}'
      AND v.event_start_utc IS NOT NULL
      AND v.date_range_status <> 'out_of_range'
)"""


def resolve_source(source: str | None = None) -> str:
    chosen = source or get_settings().cdr_source
    if chosen not in SOURCES:
        raise ValueError(f"unknown CDR source {chosen!r}; expected one of {SOURCES}")
    return chosen


def relation_sql(source: str | None = None) -> str:
    """FROM-clause relation for the chosen source (alias it ``r``)."""
    return VIEW_RELATION_SQL if resolve_source(source) == SOURCE_VIEW else "cdr_records"

OUTGOING_TYPES = (
    "OUTGOING", "OUT", "MO", "MOC", "OUTGOING_CALL", "OUTGOING CALL", "CALL_OUT",
    "VOICE_OUT", "SMS_OUT", "SMS-OUT", "SMS OUT", "SMSMO", "SMS_MO", "SMS-MO", "MO_SMS",
    "OUTGOING_SMS", "OUTGOING SMS", "SMS_OUTGOING", "SMS OUTGOING",
)
INCOMING_TYPES = (
    "INCOMING", "IN", "MT", "MTC", "INCOMING_CALL", "INCOMING CALL", "CALL_IN",
    "VOICE_IN", "SMS_IN", "SMS-IN", "SMS IN", "SMSMT", "SMS_MT", "SMS-MT", "MT_SMS",
    "INCOMING_SMS", "INCOMING SMS", "SMS_INCOMING", "SMS INCOMING",
)
DATA_TYPES = ("DATA", "GPRS", "INTERNET", "PACKET", "PDP", "DATA_SESSION")
CALL_TYPES = (
    "OUTGOING", "INCOMING", "OUT", "IN", "MO", "MT", "MOC", "MTC", "VOICE", "CALL",
    "OUTGOING_CALL", "INCOMING_CALL", "OUTGOING CALL", "INCOMING CALL",
    "CALL_OUT", "CALL_IN", "VOICE_OUT", "VOICE_IN", "MISSED", "MISSED_CALL",
)


def _lit(values: tuple[str, ...]) -> str:
    for v in values:  # constants only – guard against accidental edits
        assert all(c.isalnum() or c in " _-" for c in v), v
    return ", ".join(f"'{v}'" for v in values)


_CT = "UPPER(BTRIM(COALESCE(r.call_type, '')))"
DIRECTION_SQL = (
    f"CASE WHEN {_CT} IN ({_lit(OUTGOING_TYPES)}) THEN 'OUT' "
    f"WHEN {_CT} IN ({_lit(INCOMING_TYPES)}) THEN 'IN' ELSE 'UNKNOWN' END"
)
CATEGORY_SQL = (
    f"CASE WHEN {_CT} LIKE '%%SMS%%' THEN 'SMS' "
    f"WHEN {_CT} IN ({_lit(DATA_TYPES)}) THEN 'DATA' "
    f"WHEN {_CT} IN ({_lit(CALL_TYPES)}) OR {_CT} LIKE '%%CALL%%' OR {_CT} LIKE '%%VOICE%%' THEN 'CALL' "
    f"ELSE 'UNKNOWN' END"
)

# c01.v1 direction (relative to the A-party) and service type replace call-type guessing.
VIEW_DIRECTION_SQL = (
    "CASE r.d1_direction WHEN 'outgoing' THEN 'OUT' WHEN 'incoming' THEN 'IN' ELSE 'UNKNOWN' END"
)
VIEW_CATEGORY_SQL = (
    "CASE r.d1_service_type WHEN 'voice' THEN 'CALL' WHEN 'sms' THEN 'SMS' "
    "WHEN 'data' THEN 'DATA' ELSE 'UNKNOWN' END"
)


def legacy_rule_column(source: str | None = None) -> str:
    """The legacy table has no rule column (its canonical columns are generated from the Nepal
    function), so its rows are reported as np-msisdn.v1. In view mode the column comes from D1."""
    return ", 'np-msisdn.v1'::text AS msisdn_rule_version" if resolve_source(source) == SOURCE_LEGACY else ""


def direction_sql(source: str | None = None) -> str:
    return VIEW_DIRECTION_SQL if resolve_source(source) == SOURCE_VIEW else DIRECTION_SQL


def category_sql(source: str | None = None) -> str:
    return VIEW_CATEGORY_SQL if resolve_source(source) == SOURCE_VIEW else CATEGORY_SQL


RECORD_COLUMNS = """
    record_id, case_id, import_id, a_party, b_party, a_party_canonical, b_party_canonical,
    event_timestamp AS start_timestamp, end_timestamp, duration_seconds, call_type,
    direction, comm_category, originator, recipient, imei, imsi, msisdn_rule_version,
    tower_id AS cell_id, lac, network_type, operator_name AS source_operator, source_file
"""

# Provenance references (view mode only): the D1 evidence id and the row inside that file.
PROVENANCE_COLUMNS = ", source_file_id, source_row_number, source_record_ref"


def record_columns(source: str | None = None) -> str:
    return RECORD_COLUMNS + (PROVENANCE_COLUMNS if resolve_source(source) == SOURCE_VIEW else "")


SORT_COLUMNS = {
    "record_id": "record_id",
    "a_party": "a_party",
    "b_party": "b_party",
    "start_timestamp": "event_timestamp",
    "timestamp": "event_timestamp",
    "duration_seconds": "duration_seconds",
    "call_type": "call_type",
    "imei": "imei",
    "imsi": "imsi",
    "cell_id": "tower_id",
    "lac": "lac",
    "network_type": "network_type",
    "source_operator": "operator_name",
}


@dataclass
class CdrFilters:
    case_id: str
    number: str | None = None
    number_match: str = "partial"          # exact | partial
    party_role: str = "any"                # any | a_party | b_party
    counterparty: str | None = None        # exact; with `number`: records between the two
    imei: str | None = None
    imsi: str | None = None
    call_type: str | None = None
    direction: str | None = None           # incoming | outgoing | unknown
    comm_category: str | None = None       # call | sms | data | unknown
    cell_id: str | None = None
    cell_ids: list[str] | None = None      # resolved by Developer 3 geo integration
    lac: str | None = None
    network_type: str | None = None
    operator: str | None = None
    start: datetime | None = None
    end: datetime | None = None
    record_ids: list[str] = field(default_factory=list)
    numbers_any: list[str] | None = None   # canonical numbers (any supported rule) on either side
    imeis_any: list[str] | None = None
    own_any: tuple[list[str], list[str], list[str]] | None = None  # (numbers, imeis, imsis): served-subscriber side matches ANY
    source: str | None = None              # None = CDR_SOURCE setting (tests may force one)
    msisdn_rule: str | None = None         # rule for `number` / `counterparty`; None = active rule


def scoped_cte(f: CdrFilters) -> tuple[str, list[Any]]:
    """Return ``WITH ... scoped AS (...)`` SQL plus its parameters."""
    if not f.case_id:
        raise ValueError("case_id is required: every CDR query is case-scoped")
    source = resolve_source(f.source)
    category = category_sql(source)
    where = ["r.case_id = %s"]
    params: list[Any] = [f.case_id]

    if f.imei:
        where.append("r.imei = %s")
        params.append(f.imei.strip())
    if f.imsi:
        where.append("r.imsi = %s")
        params.append(f.imsi.strip())
    if f.call_type:
        where.append(f"{_CT} = UPPER(BTRIM(%s))")
        params.append(f.call_type)
    if f.comm_category:
        where.append(f"({category}) = %s")
        params.append(f.comm_category.upper())
    if f.cell_id:
        where.append("r.tower_id = %s")
        params.append(f.cell_id.strip())
    if f.cell_ids is not None:
        where.append("r.tower_id = ANY(%s)")
        params.append(list(f.cell_ids))
    if f.lac:
        where.append("r.lac = %s")
        params.append(f.lac.strip())
    if f.network_type:
        where.append("UPPER(r.network_type) = UPPER(%s)")
        params.append(f.network_type.strip())
    if f.operator:
        where.append("r.operator_name ILIKE %s")
        params.append(f"%{f.operator.strip()}%")
    if f.start:
        where.append("r.event_timestamp >= %s")
        params.append(f.start)
    if f.end:
        where.append("r.event_timestamp < %s")
        params.append(f.end)
    if f.record_ids:
        where.append("r.record_id = ANY(%s)")
        params.append(list(f.record_ids))
    if f.numbers_any is not None:
        where.append("(r.a_party_canonical = ANY(%s) OR r.b_party_canonical = ANY(%s))")
        params.extend([list(f.numbers_any), list(f.numbers_any)])
    if f.imeis_any is not None:
        where.append("r.imei = ANY(%s)")
        params.append(list(f.imeis_any))
    if f.own_any is not None:
        own_numbers, own_imeis, own_imsis = f.own_any
        where.append("(r.a_party_canonical = ANY(%s) OR r.imei = ANY(%s) OR r.imsi = ANY(%s))")
        params.extend([list(own_numbers), list(own_imeis), list(own_imsis)])

    # --- party filters -------------------------------------------------
    number_pred = None  # (predicate template with {side}, value) for the direction rule
    if f.number:
        sides = {"a_party": ["a_party"], "b_party": ["b_party"]}.get(f.party_role, ["a_party", "b_party"])
        canonical = canonical_msisdn(f.number, f.msisdn_rule).canonical
        if f.number_match == "exact" and canonical is None:
            # No canonical value (short code, landline, foreign, ...): match the ORIGINAL
            # recorded value verbatim, and only on parties that have no canonical value.
            # Nothing is inferred about identity.
            value = f.number.strip()
            tpl = "({p}{side}_canonical IS NULL AND BTRIM({p}{side}) = %s)"
        elif f.number_match == "exact":
            value, tpl = canonical, "{p}{side}_canonical = %s"
        else:
            value, tpl = partial_number_pattern(f.number), "{p}{side}_canonical LIKE %s"
        where.append("(" + " OR ".join(tpl.format(p="r.", side=s) for s in sides) + ")")
        params.extend([value] * len(sides))
        number_pred = (tpl, value)
    if f.counterparty:
        rule = canonical_msisdn(f.counterparty, f.msisdn_rule).rule_version
        cp = canonical_msisdn(f.counterparty, f.msisdn_rule).canonical
        if cp is None:
            raise ValueError(
                f"counterparty has no canonical {rule} number; records between two numbers "
                "can only be matched on canonical numbers."
            )
        if f.number:
            where.append("(r.a_party_canonical = %s OR r.b_party_canonical = %s)")
            params.extend([cp, cp])
        else:
            where.append("r.b_party_canonical = %s")
            params.append(cp)

    sql = f"""
        WITH base AS (
            SELECT r.*, ({direction_sql(source)}) AS direction, ({category}) AS comm_category
                   {legacy_rule_column(source)}
            FROM {relation_sql(source)} r
            WHERE {' AND '.join(where)}
        ),
        oriented AS (
            SELECT base.*,
                   CASE WHEN direction = 'IN' THEN b_party_canonical ELSE a_party_canonical END AS originator,
                   CASE WHEN direction = 'IN' THEN a_party_canonical ELSE b_party_canonical END AS recipient
            FROM base
        ),
        scoped AS (
            SELECT * FROM oriented WHERE {{direction_where}}
        )
    """
    dir_where, dir_params = "TRUE", []
    if f.direction:
        d = f.direction.lower()
        if d == "unknown":
            dir_where = "direction = 'UNKNOWN'"
        elif number_pred is not None:
            # Direction relative to the searched number (search rule):
            #   outgoing -> record direction OUT and the number matches the A-party
            #   incoming -> record direction IN  and the number matches the B-party
            # This is ANDed with the party_role filter above, so e.g.
            # party_role=b_party + outgoing correctly yields no records.
            side = "b_party" if d == "incoming" else "a_party"
            dir_where = "direction = %s AND " + number_pred[0].format(p="", side=side)
            dir_params = ["IN" if d == "incoming" else "OUT", number_pred[1]]
        else:
            # Direction relative to the served subscriber (a_party).
            dir_where = "direction = %s"
            dir_params = ["IN" if d == "incoming" else "OUT"]
    sql = sql.replace("{direction_where}", dir_where)
    return sql, params + dir_params


def _fetchall(conn: psycopg.Connection, sql: str, params: list[Any]) -> list[dict]:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchall()


def _fetchone(conn: psycopg.Connection, sql: str, params: list[Any]) -> dict:
    with conn.cursor(row_factory=dict_row) as cur:
        cur.execute(sql, params)
        return cur.fetchone()


# ---------------------------------------------------------------------------
# Search / records
# ---------------------------------------------------------------------------

def search_records(
    conn: psycopg.Connection, f: CdrFilters, *, sort_by: str, sort_order: str,
    limit: int | None, offset: int,
) -> tuple[list[dict], int]:
    cte, params = scoped_cte(f)
    total = _fetchone(conn, f"{cte} SELECT COUNT(*) AS n FROM scoped", params)["n"]
    col = SORT_COLUMNS.get(sort_by, "event_timestamp")
    order = "ASC" if sort_order.lower() == "asc" else "DESC"
    sql = f"""{cte}
        SELECT {record_columns(f.source)} FROM scoped
        ORDER BY {col} {order} NULLS LAST, record_id {order}
    """
    page_params = list(params)
    if limit is not None:
        sql += " LIMIT %s OFFSET %s"
        page_params += [limit, offset]
    return _fetchall(conn, sql, page_params), total


def get_record(
    conn: psycopg.Connection, case_id: str, record_id: str, source: str | None = None
) -> dict | None:
    cte, params = scoped_cte(CdrFilters(case_id=case_id, record_ids=[record_id], source=source))
    rows = _fetchall(
        conn,
        f"""{cte} SELECT {record_columns(source)}, source_row, created_at AS ingested_at
            FROM scoped""",
        params,
    )
    return rows[0] if rows else None


def list_cases(conn: psycopg.Connection, source: str | None = None) -> list[dict]:
    if resolve_source(source) == SOURCE_VIEW:
        # No D2 case registry in view mode: cases are those present in the view. The caller
        # still filters the list with the case access policy.
        return _fetchall(
            conn,
            f"""
            SELECT r.case_id, NULL::timestamptz AS created_at,
                   COUNT(*) AS record_count,
                   MIN(r.event_timestamp) AS first_record_at,
                   MAX(r.event_timestamp) AS last_record_at
            FROM {VIEW_RELATION_SQL} r GROUP BY r.case_id ORDER BY r.case_id
            """,
            [],
        )
    return _fetchall(
        conn,
        """
        SELECT c.case_id, c.created_at,
               COUNT(r.record_id) AS record_count,
               MIN(r.event_timestamp) AS first_record_at,
               MAX(r.event_timestamp) AS last_record_at
        FROM cases c LEFT JOIN cdr_records r ON r.case_id = c.case_id
        GROUP BY c.case_id, c.created_at ORDER BY c.case_id
        """,
        [],
    )


def filter_options(
    conn: psycopg.Connection, case_id: str, source: str | None = None
) -> dict[str, list[str]]:
    rel = relation_sql(source)
    rows = _fetchall(
        conn,
        f"""
        SELECT 'call_type' AS k, call_type AS v FROM {rel} x WHERE case_id = %s AND call_type IS NOT NULL
        UNION SELECT 'network_type', network_type FROM {rel} x WHERE case_id = %s AND network_type IS NOT NULL
        UNION SELECT 'operator', operator_name FROM {rel} x WHERE case_id = %s AND operator_name IS NOT NULL
        UNION SELECT 'lac', lac FROM {rel} x WHERE case_id = %s AND lac IS NOT NULL AND lac <> ''
        """,
        [case_id] * 4,
    )
    out: dict[str, list[str]] = {"call_type": [], "network_type": [], "operator": [], "lac": []}
    for row in rows:
        out[row["k"]].append(row["v"])
    for v in out.values():
        v.sort()
    return out


# ---------------------------------------------------------------------------
# Aggregations used by the analytics services
# ---------------------------------------------------------------------------

def case_overview(conn: psycopg.Connection, f: CdrFilters) -> dict:
    cte, params = scoped_cte(f)
    row = _fetchone(
        conn,
        f"""{cte}
        SELECT COUNT(*) AS total_records,
               COUNT(*) FILTER (WHERE direction = 'IN')  AS incoming_records,
               COUNT(*) FILTER (WHERE direction = 'OUT') AS outgoing_records,
               COUNT(*) FILTER (WHERE direction = 'UNKNOWN') AS unknown_direction_records,
               COUNT(*) FILTER (WHERE comm_category = 'SMS') AS sms_records,
               COUNT(*) FILTER (WHERE comm_category = 'CALL') AS call_records,
               COUNT(*) FILTER (WHERE comm_category = 'DATA') AS data_records,
               COALESCE(SUM(duration_seconds), 0) AS total_duration_seconds,
               ROUND(AVG(duration_seconds)::numeric, 2) AS average_duration_seconds,
               (SELECT COUNT(*) FROM (SELECT a_party_canonical AS n FROM scoped UNION
                                      SELECT b_party_canonical FROM scoped) u WHERE n IS NOT NULL)
                   AS unique_numbers,
               COUNT(*) FILTER (WHERE a_party_canonical IS NULL OR b_party_canonical IS NULL)
                   AS records_without_canonical_party,
               COUNT(DISTINCT imei) FILTER (WHERE imei IS NOT NULL AND imei <> '') AS unique_imeis,
               COUNT(DISTINCT imsi) FILTER (WHERE imsi IS NOT NULL AND imsi <> '') AS unique_imsis,
               COUNT(DISTINCT tower_id) FILTER (WHERE tower_id IS NOT NULL AND tower_id <> '') AS unique_cells,
               MIN(event_timestamp) AS first_record_at,
               MAX(event_timestamp) AS last_record_at
        FROM scoped
        """,
        params,
    )
    avg = row["average_duration_seconds"]
    row["average_duration_seconds"] = float(avg) if avg is not None else None
    row["total_duration_seconds"] = int(row["total_duration_seconds"])
    return row


def pair_aggregates(conn: psycopg.Connection, f: CdrFilters, limit: int, max_ids: int) -> list[dict]:
    """Communication aggregated per oriented (originator, recipient) pair."""
    cte, params = scoped_cte(f)
    return _fetchall(
        conn,
        f"""{cte}
        SELECT originator AS source, recipient AS target,
               (direction <> 'UNKNOWN') AS direction_known,
               COUNT(*) AS record_count,
               COUNT(*) FILTER (WHERE comm_category = 'CALL') AS call_count,
               COUNT(*) FILTER (WHERE comm_category = 'SMS') AS sms_count,
               COUNT(*) FILTER (WHERE comm_category NOT IN ('CALL', 'SMS')) AS other_count,
               COALESCE(SUM(duration_seconds), 0) AS total_duration_seconds,
               MIN(event_timestamp) AS first_observed, MAX(event_timestamp) AS last_observed,
               (ARRAY_AGG(record_id ORDER BY event_timestamp, record_id))[1:%s] AS record_ids
        FROM scoped
        WHERE originator IS NOT NULL AND recipient IS NOT NULL
        GROUP BY originator, recipient, (direction <> 'UNKNOWN')
        ORDER BY record_count DESC, source, target
        LIMIT %s
        """,
        params + [max_ids, limit],
    )


def party_roles(
    conn: psycopg.Connection, case_id: str, numbers: list[str], source: str | None = None
) -> dict[str, dict]:
    """How each number appears in the case (as served a-party and/or counterparty)
    plus distinct original spellings – case-wide, independent of other filters."""
    if not numbers:
        return {}
    rel = relation_sql(source)
    rows = _fetchall(
        conn,
        f"""
        SELECT n, BOOL_OR(is_a) AS served, ARRAY_AGG(DISTINCT raw) AS raw_values,
               SUM(cnt) AS record_count
        FROM (
            SELECT a_party_canonical AS n, TRUE AS is_a, a_party AS raw, COUNT(*) AS cnt
            FROM {rel} x WHERE case_id = %s AND a_party_canonical = ANY(%s) GROUP BY 1, 2, 3
            UNION ALL
            SELECT b_party_canonical, FALSE, b_party, COUNT(*)
            FROM {rel} x WHERE case_id = %s AND b_party_canonical = ANY(%s) GROUP BY 1, 2, 3
        ) x GROUP BY n
        """,
        [case_id, numbers, case_id, numbers],
    )
    return {r["n"]: r for r in rows}


def device_aggregates(conn: psycopg.Connection, f: CdrFilters, max_ids: int) -> list[dict]:
    """(number, IMEI, IMSI) observations of the served a-party. A-parties without a
    canonical number are left out: no device association is attached to a guessed identity."""
    cte, params = scoped_cte(f)
    return _fetchall(
        conn,
        f"""{cte}
        SELECT a_party_canonical AS number, NULLIF(BTRIM(imei), '') AS imei, NULLIF(BTRIM(imsi), '') AS imsi,
               COUNT(*) AS record_count,
               MIN(event_timestamp) AS first_observed, MAX(event_timestamp) AS last_observed,
               (ARRAY_AGG(record_id ORDER BY event_timestamp, record_id))[1:%s] AS record_ids
        FROM scoped
        WHERE a_party_canonical IS NOT NULL
        GROUP BY 1, 2, 3
        ORDER BY number, first_observed
        """,
        [*params, max_ids],
    )


def device_timeline(conn: psycopg.Connection, f: CdrFilters, numbers: list[str]) -> list[dict]:
    cte, params = scoped_cte(f)
    return _fetchall(
        conn,
        f"""{cte}
        SELECT a_party_canonical AS number, NULLIF(BTRIM(imei), '') AS imei, event_timestamp, record_id
        FROM scoped WHERE a_party_canonical = ANY(%s)
        ORDER BY a_party_canonical, event_timestamp, record_id
        """,
        [*params, numbers],
    )


def event_rows(conn: psycopg.Connection, f: CdrFilters, columns: str | None = None) -> list[dict]:
    """Row-level stream (ordered by time) used by behaviour / anomaly rules."""
    cte, params = scoped_cte(f)
    cols = columns or (
        "record_id, a_party, b_party, a_party_canonical, b_party_canonical, originator, recipient, "
        "direction, comm_category, "
        "event_timestamp, duration_seconds, call_type, imei, imsi, tower_id, lac, network_type"
    )
    return _fetchall(conn, f"{cte} SELECT {cols} FROM scoped ORDER BY event_timestamp, record_id", params)


def view_exclusion_counts(conn: psycopg.Connection, case_id: str) -> dict[str, int]:
    """Rows of the case that view mode leaves out, by reason (counts only, never values)."""
    if not case_id:
        raise ValueError("case_id is required: every CDR query is case-scoped")
    row = _fetchone(
        conn,
        f"""
        SELECT COUNT(*) AS total_rows,
               COUNT(*) FILTER (WHERE event_start_utc IS NULL) AS excluded_no_utc_start,
               COUNT(*) FILTER (WHERE event_start_utc IS NOT NULL
                                AND date_range_status = 'out_of_range') AS excluded_out_of_range
        FROM {VIEW_NAME} WHERE case_id = %s AND schema_version = '{CONTRACT_VERSION}'
        """,
        [case_id],
    )
    return {k: int(v) for k, v in row.items()}
