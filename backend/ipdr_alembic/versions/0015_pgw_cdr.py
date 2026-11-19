"""Data kind ``pgw_cdr`` for 3GPP PGW-CDR files in ASN.1 BER (SEC-20). Only the ``ingest_batches.data_kind``
CHECK constraint changes.

Revision ID: 0015_pgw_cdr
Revises: 0014_mfa
Create Date: 2026-11-08
"""
from __future__ import annotations

from alembic import op

revision = "0015_pgw_cdr"
down_revision = "0014_mfa"
branch_labels = None
depends_on = None

OLD = ("ipdr_csv", "cgnat_log", "radius_acct", "cdr_csv", "netflow_v5", "netflow_v9", "ipfix", "sflow", "custom")
NEW = OLD + ("pgw_cdr",)


def _set(kinds: tuple) -> None:
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(kinds))


def upgrade() -> None:
    _set(NEW)


def downgrade() -> None:
    _set(OLD)            # fails while pgw_cdr batches exist: custody records are permanent
