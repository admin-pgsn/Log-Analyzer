"""Allow a failed ingest batch to be retried on the same custody record (SEC-04).

Without this, a batch that failed (parser defect, crash) could never be loaded: failed batches were
frozen and the same file cannot be received twice (UNIQUE data_kind + sha256).

Changes:
* ``ingest_batches.attempt`` (1..100, default 1).
* Custody guard: the only way out of ``failed`` is ``failed → parsing`` with ``attempt`` increased by
  exactly 1; on that transition the parser identity may change (a fixed parser version). Custody
  fields stay immutable; ``completed`` batches stay frozen; DELETE stays forbidden.

Revision ID: 0006_ingest_retry
Revises: 0005_intel_geo_anomaly_audit
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0006_ingest_retry"
down_revision = "0005_intel_geo_anomaly_audit"
branch_labels = None
depends_on = None

CUSTODY_FIELDS_CHANGED = """
               NEW.id IS DISTINCT FROM OLD.id
               OR NEW.operator_id IS DISTINCT FROM OLD.operator_id
               OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
               OR NEW.data_kind IS DISTINCT FROM OLD.data_kind
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
               OR NEW.file_size_bytes IS DISTINCT FROM OLD.file_size_bytes
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.legal_ref IS DISTINCT FROM OLD.legal_ref
               OR NEW.received_by IS DISTINCT FROM OLD.received_by
               OR NEW.received_at IS DISTINCT FROM OLD.received_at
               OR NEW.transport IS DISTINCT FROM OLD.transport
               OR NEW.storage_path IS DISTINCT FROM OLD.storage_path
               OR NEW.created_at IS DISTINCT FROM OLD.created_at"""

GUARD_V2 = f"""
CREATE OR REPLACE FUNCTION ipdr_ingest_batches_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    is_retry boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'DELETE on table ingest_batches is not allowed: custody records are permanent'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION 'ingest batch % is completed, and can no longer change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF {CUSTODY_FIELDS_CHANGED} THEN
        RAISE EXCEPTION 'custody fields of ingest batch % are immutable', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    is_retry := OLD.status = 'failed' AND NEW.status = 'parsing';
    IF OLD.status = 'failed' AND NOT is_retry THEN
        RAISE EXCEPTION 'ingest batch % is failed; it can only be retried (failed -> parsing)', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt + 1 THEN
        RAISE EXCEPTION 'retry of ingest batch % must increase attempt from % to %', OLD.id, OLD.attempt, OLD.attempt + 1
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt THEN
        RAISE EXCEPTION 'attempt of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND (
           (OLD.parser_name IS NOT NULL AND NEW.parser_name IS DISTINCT FROM OLD.parser_name)
        OR (OLD.parser_version IS NOT NULL AND NEW.parser_version IS DISTINCT FROM OLD.parser_version)) THEN
        RAISE EXCEPTION 'parser identity of ingest batch % is already set', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'received' AND NEW.status IN ('parsing', 'failed'))
        OR (OLD.status = 'parsing' AND NEW.status IN ('completed', 'failed'))
        OR is_retry) THEN
        RAISE EXCEPTION 'ingest batch status cannot change from % to %', OLD.status, NEW.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$
"""

GUARD_V1 = f"""
CREATE OR REPLACE FUNCTION ipdr_ingest_batches_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'DELETE on table ingest_batches is not allowed: custody records are permanent'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status IN ('completed', 'failed') THEN
        RAISE EXCEPTION 'ingest batch % is %, and can no longer change', OLD.id, OLD.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF {CUSTODY_FIELDS_CHANGED} THEN
        RAISE EXCEPTION 'custody fields of ingest batch % are immutable', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF (OLD.parser_name IS NOT NULL AND NEW.parser_name IS DISTINCT FROM OLD.parser_name)
       OR (OLD.parser_version IS NOT NULL AND NEW.parser_version IS DISTINCT FROM OLD.parser_version) THEN
        RAISE EXCEPTION 'parser identity of ingest batch % is already set', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'received' AND NEW.status IN ('parsing', 'failed'))
        OR (OLD.status = 'parsing' AND NEW.status IN ('completed', 'failed'))) THEN
        RAISE EXCEPTION 'ingest batch status cannot change from % to %', OLD.status, NEW.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$
"""


def upgrade() -> None:
    op.add_column("ingest_batches", sa.Column("attempt", sa.SmallInteger, nullable=False, server_default=sa.text("1")))
    op.create_check_constraint(op.f("ck_ingest_batches_attempt_range"), "ingest_batches", "attempt BETWEEN 1 AND 100")
    op.execute(GUARD_V2)


def downgrade() -> None:
    op.execute(GUARD_V1)
    op.drop_constraint(op.f("ck_ingest_batches_attempt_range"), "ingest_batches", type_="check")
    op.drop_column("ingest_batches", "attempt")
