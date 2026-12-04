"""The same file may be uploaded for several cases.

The application already allows it (``_raise_if_duplicate`` in ingest/service.py is switched off: "same file may be uploaded
to multiple cases"), but the unique index on (data_kind, sha256) still refused the second upload with a database error
(HTTP 500). The unique index becomes an ordinary index, so lookups by file fingerprint stay fast. Every upload keeps its
own batch, SHA-256, custody record and audit entry; no data is changed.

Downgrade recreates the unique index and refuses while the same file has been received more than once.

Revision ID: 0025_allow_same_file_in_cases
Revises: 0024_export_delete
Create Date: 2026-12-03
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0025_allow_same_file_in_cases"
down_revision = "0024_export_delete"
branch_labels = None
depends_on = None

INDEX = "uq_ingest_batches_data_kind_sha256"
LOOKUP = "ix_ingest_batches_data_kind_sha256"


def upgrade() -> None:
    op.execute(f'DROP INDEX IF EXISTS "{INDEX}"')
    op.create_index(LOOKUP, "ingest_batches", ["data_kind", "sha256"], postgresql_where=sa.text("status <> 'deleted'"))


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text(
            "SELECT count(*) FROM (SELECT 1 FROM ingest_batches WHERE status <> 'deleted' "
            "GROUP BY data_kind, sha256 HAVING count(*) > 1) d")).scalar():
        raise RuntimeError("cannot downgrade below 0025_allow_same_file_in_cases: the same file was received more than once")
    op.drop_index(LOOKUP, table_name="ingest_batches")
    op.create_index(INDEX, "ingest_batches", ["data_kind", "sha256"], unique=True, postgresql_where=sa.text("status <> 'deleted'"))
