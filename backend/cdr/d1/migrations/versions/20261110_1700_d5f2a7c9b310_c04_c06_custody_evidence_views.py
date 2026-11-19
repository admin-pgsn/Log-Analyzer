"""c04.v1 / c06.v1 read-only custody and evidence views for Developer 3 (C-06)

Additive only. No table, column, constraint or row is changed; no backfill.

Creates, in the D1-owned schema `cdr_contract` (created by revision c3a91f5d7e20):
- view `cdr_contract.source_files_v1`: evidence metadata of one source file (C-04 metadata part).
- view `cdr_contract.custody_events_v1`: the per-file custody hash chain (C-06 read part).
  `details` is NOT exposed as stored: it holds the internal storage key and the client address.
  The view returns `details_public`, built from an allow-list of non-sensitive keys.
- SELECT on both views for the existing NOLOGIN group role `cdr_contract_reader` (only if it
  exists; creating roles stays a DBA task, see backend/scripts/db/contract_reader_custody.sql).

The views run with their owner's rights; the reader gets no privilege on `public.*`.
No credentials, no LOGIN role and no password are created. Downgrade drops the two views only.

Revision ID: d5f2a7c9b310
Revises: c3a91f5d7e20
Create Date: 2026-11-10 17:00:00.000000+00:00

"""
from typing import Sequence, Union

import os

from alembic import op


# revision identifiers, used by Alembic.
revision: str = 'd5f2a7c9b310'
down_revision: Union[str, Sequence[str], None] = 'c3a91f5d7e20'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

SCHEMA = "cdr_contract"
READER_ROLE = "cdr_contract_reader"
# Schema of the D1 tables the views read. "public" when D1 has its own database; the single-database deployment sets
# D1_DB_SCHEMA=cdr_d1 (backend/cdr/runner/common.py), because every service shares one database there.
TABLE_SCHEMA = os.environ.get("D1_DB_SCHEMA", "public")
EVIDENCE_VIEW = f"{SCHEMA}.source_files_v1"
CUSTODY_VIEW = f"{SCHEMA}.custody_events_v1"

# Keys of custody_events.details that may leave D1. Everything else (storage_key,
# client_address, original_filename, requested_by, timezone_confirmation, ...) stays in D1.
PUBLIC_DETAIL_KEYS: tuple[str, ...] = (
    "algorithm", "size_bytes", "status", "attempt", "parser", "warnings", "total_rows",
    "accepted_rows", "rejected_rows", "duplicate_rows", "file_format", "format_source",
    "storage_backend",
)

_public_details = ", ".join(f"'{k}', e.details -> '{k}'" for k in PUBLIC_DETAIL_KEYS)

EVIDENCE_COLUMNS: tuple[tuple[str, str], ...] = (
    ("schema_version", "'c04.v1'::text"),
    ("evidence_id", "f.id"),                                 # = c01 source_file_id
    ("case_id", "f.case_id"),
    ("import_id", "f.import_id"),
    ("original_filename", "f.original_filename"),            # display only
    ("recorded_sha256", "f.sha256"),                         # SHA-256 of the original bytes
    ("hash_algorithm", "'sha-256'::text"),
    ("size_bytes", "f.size_bytes"),
    ("received_at", "f.received_at"),
    ("media_type", "COALESCE(f.detected_media_type, f.declared_media_type)"),
    ("status", "f.status"),
    ("total_rows", "f.total_rows"),
)

CUSTODY_COLUMNS: tuple[tuple[str, str], ...] = (
    ("schema_version", "'c06.v1'::text"),
    ("event_id", "e.id"),
    ("source_file_id", "e.source_file_id"),                  # = C-04 evidence_id
    ("case_id", "e.case_id"),
    ("import_id", "e.import_id"),
    ("sequence_number", "e.sequence_number"),
    ("event_type", "e.event_type"),
    ("occurred_at", "e.occurred_at"),
    ("actor_type", "e.actor_type"),
    ("actor_id", "e.actor_id"),
    ("sha256_observed", "e.sha256_observed"),
    ("previous_event_hash", "e.previous_event_hash"),
    ("event_hash", "e.event_hash"),
    ("details_public", f"jsonb_strip_nulls(jsonb_build_object({_public_details}))"),
)


def _view_sql(name: str, columns: tuple[tuple[str, str], ...], table: str, alias: str) -> str:
    select_list = ",\n    ".join(f"{expr} AS {col}" for col, expr in columns)
    return f"CREATE VIEW {name} AS\nSELECT\n    {select_list}\nFROM {TABLE_SCHEMA}.{table} AS {alias}"


def _grant_sql() -> str:
    return f"""DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = '{READER_ROLE}') THEN
        GRANT USAGE ON SCHEMA {SCHEMA} TO {READER_ROLE};
        GRANT SELECT ON {EVIDENCE_VIEW} TO {READER_ROLE};
        GRANT SELECT ON {CUSTODY_VIEW} TO {READER_ROLE};
    END IF;
END
$$"""


def upgrade() -> None:
    """Upgrade schema."""
    op.execute(_view_sql(EVIDENCE_VIEW, EVIDENCE_COLUMNS, "source_files", "f"))
    op.execute(_view_sql(CUSTODY_VIEW, CUSTODY_COLUMNS, "custody_events", "e"))
    for view in (EVIDENCE_VIEW, CUSTODY_VIEW):
        op.execute(f"REVOKE ALL ON {view} FROM PUBLIC")
    op.execute(f"COMMENT ON VIEW {EVIDENCE_VIEW} IS 'c04.v1 read-only evidence metadata for Developer 3'")
    op.execute(f"COMMENT ON VIEW {CUSTODY_VIEW} IS 'c06.v1 read-only custody chain for Developer 3; details_public is an allow-list'")
    op.execute(_grant_sql())


def downgrade() -> None:
    """Downgrade schema."""
    op.execute(f"DROP VIEW {CUSTODY_VIEW}")
    op.execute(f"DROP VIEW {EVIDENCE_VIEW}")
