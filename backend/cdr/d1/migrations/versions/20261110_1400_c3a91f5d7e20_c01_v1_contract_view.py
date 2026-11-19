"""c01.v1 read-only contract view for Developer 2 and Developer 3 (S5-A)

Additive only. No table, column, constraint or row is changed; no backfill.

Creates:
- schema `cdr_contract` (D1-owned; holds only versioned read-only projections)
- view `cdr_contract.cdr_records_v1`: one row per `public.cdr_records` row, with the agreed
  `c01.v1` field names (integration/CONTRACT_MATRIX.md section 2; same names the D3 adapter
  `dev1_db_view` reads). Fields D1 does not store yet are NULL (mcc, mnc, cell_attribution).
- NOLOGIN group role `cdr_contract_reader` with USAGE on the schema and SELECT on the view
  ONLY. It receives no privilege on `public.*`; the view runs with its owner's rights.

Role creation needs CREATEROLE. In an environment hardened with
backend/scripts/db/secure_roles.sql the migration runs as `cdr_owner`, cannot create
roles, and skips the role and its grants with a NOTICE. The DBA then runs
backend/scripts/db/contract_reader_role.sql, which creates the role, grants it and shows how
to create consumer LOGIN roles (passwords are set interactively; none are stored anywhere).

No credentials, no LOGIN role and no password are created by this migration. Downgrade
drops the view and the schema; it never drops the cluster-wide role (DBA decision).

THIS REVISION HAS NOT BEEN RUN against any database (S5-A, 2026-11-10).

Revision ID: c3a91f5d7e20
Revises: b7c4d2e9f1a3
Create Date: 2026-11-10 14:00:00.000000+00:00

"""
from typing import Sequence, Union

import os

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'c3a91f5d7e20'
down_revision: Union[str, Sequence[str], None] = 'b7c4d2e9f1a3'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

CONTRACT_VERSION = "c01.v1"
SCHEMA = "cdr_contract"
VIEW = "cdr_records_v1"
QUALIFIED_VIEW = f"{SCHEMA}.{VIEW}"
READER_ROLE = "cdr_contract_reader"
# Schema of the D1 tables the views read. "public" when D1 has its own database; the single-database deployment sets
# D1_DB_SCHEMA=cdr_d1 (backend/cdr/runner/common.py), because every service shares one database there.
TABLE_SCHEMA = os.environ.get("D1_DB_SCHEMA", "public")

# Output column -> SQL expression over `public.cdr_records AS r`, in view column order.
# Names follow CONTRACT_MATRIX section 2 (+ msisdn_rule_version from IB-2 / OPEN-02).
VIEW_COLUMNS: tuple[tuple[str, str], ...] = (
    # contract version
    ("schema_version", f"'{CONTRACT_VERSION}'::text"),
    # identity and provenance
    ("record_id", "r.id"),                                   # D1 UUID, globally unique
    ("source_record_ref", "r.record_id"),                    # operator id, not unique (#24)
    ("case_id", "r.case_id"),
    ("import_id", "r.import_id"),
    ("source_file_id", "r.source_file_id"),                  # = C-04 evidence_id
    ("source_row_number", "r.source_row_number"),
    ("source_file_name", "r.source_file"),                   # display only
    ("record_fingerprint", "r.record_fingerprint"),
    ("ingested_at", "r.created_at"),
    # time (only event_start_utc may be computed with)
    ("event_start_utc", "r.timestamp_utc"),
    ("event_start_local", "r.\"timestamp\""),
    ("event_start_offset_minutes", "r.timestamp_utc_offset_minutes"),
    ("event_start_tz_source", "r.timestamp_tz_source"),
    ("event_end_utc",                                        # OPEN-07: derived, never guessed
     "CASE WHEN r.timestamp_utc IS NOT NULL AND r.duration_seconds IS NOT NULL "
     "THEN r.timestamp_utc + make_interval(secs => r.duration_seconds) END"),
    ("duration_seconds", "r.duration_seconds"),
    # call type and direction
    ("call_type_raw", "r.call_type"),
    ("direction", "r.call_direction"),                       # incoming | outgoing | NULL
    ("service_type", "r.service_type"),                      # voice | sms | data | NULL
    # parties (canonical np-msisdn.v1 and originals)
    ("a_party", "r.a_party_canonical"),
    ("b_party", "r.b_party_canonical"),
    ("a_party_raw", "r.a_party"),
    ("b_party_raw", "r.b_party"),
    ("msisdn_rule_version", "r.msisdn_rule_version"),
    # device
    ("imei", "r.imei"),
    ("imsi", "r.imsi"),
    # cell / network / operator
    ("cell_raw", "r.tower_id"),                              # operator cell ref, not a tower
    ("area_code_raw", "r.lac"),
    ("mcc", "NULL::text"),                                   # not stored by D1 (OPEN-04)
    ("mnc", "NULL::text"),                                   # not stored by D1 (OPEN-04)
    ("network_type_raw", "r.network_type"),
    ("network_generation", "r.network_generation"),
    ("operator_raw", "r.operator"),
    ("cell_attribution", "NULL::text"),                      # not declared by D1 (OPEN-09)
    # data quality
    ("date_range_status", "COALESCE(r.date_range_status, 'not_evaluated')"),
)

VIEW_COMMENT = (
    f"{CONTRACT_VERSION} read-only projection of Developer 1 cdr_records for Developer 2/3. "
    "Compute only with event_start_utc; exclude date_range_status = out_of_range unless asked."
)


def _view_sql() -> str:
    select_list = ",\n    ".join(f"{expr} AS {name}" for name, expr in VIEW_COLUMNS)
    return f"CREATE VIEW {QUALIFIED_VIEW} AS\nSELECT\n    {select_list}\nFROM {TABLE_SCHEMA}.cdr_records AS r"


def _role_sql() -> str:
    return f"""DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '{READER_ROLE}') THEN
        BEGIN
            CREATE ROLE {READER_ROLE} NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
        EXCEPTION WHEN insufficient_privilege THEN
            RAISE NOTICE '{READER_ROLE} not created (no CREATEROLE); run backend/scripts/db/contract_reader_role.sql as a DBA';
        END;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{READER_ROLE}') THEN
        GRANT USAGE ON SCHEMA {SCHEMA} TO {READER_ROLE};
        GRANT SELECT ON {QUALIFIED_VIEW} TO {READER_ROLE};
    END IF;
END
$$"""


def upgrade() -> None:
    """Upgrade schema."""
    # In the single-database deployment provision.py creates the schema first (owned by this login, which has no CREATE
    # privilege on the shared database). CREATE SCHEMA IF NOT EXISTS would still check that privilege, so test first.
    op.execute(
        f"DO $$ BEGIN IF NOT EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = '{SCHEMA}') "
        f"THEN CREATE SCHEMA {SCHEMA}; END IF; END $$"
    )
    op.execute(f"REVOKE ALL ON SCHEMA {SCHEMA} FROM PUBLIC")
    op.execute(_view_sql())
    op.execute(f"REVOKE ALL ON {QUALIFIED_VIEW} FROM PUBLIC")
    op.execute(f"COMMENT ON VIEW {QUALIFIED_VIEW} IS '{VIEW_COMMENT}'")
    op.execute(_role_sql())


def downgrade() -> None:
    """Downgrade schema. The cluster-wide role is left for the DBA to drop."""
    op.execute(f"DROP VIEW {QUALIFIED_VIEW}")
    op.execute(f"DROP SCHEMA {SCHEMA}")
