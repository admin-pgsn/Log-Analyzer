"""Intake batches with immutable chain-of-custody fields, and parse rejects (SEC-02).

Revision ID: 0003_intake_custody
Revises: 0002_core_reference
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision = "0003_intake_custody"
down_revision = "0002_core_reference"
branch_labels = None
depends_on = None

SHA256_RE = r"^[0-9a-f]{64}$"
DATA_KINDS = ("ipdr_csv", "cgnat_log", "radius_acct", "cdr_csv", "netflow_v5", "netflow_v9", "ipfix", "sflow")
BATCH_STATUSES = ("received", "parsing", "completed", "failed")


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    op.create_table(
        "ingest_batches",
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("source_kind", sa.String(16), nullable=False),
        sa.Column("data_kind", sa.String(16), nullable=False),
        sa.Column("original_filename", sa.String(512)),
        sa.Column("file_size_bytes", sa.BigInteger),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("legal_ref", sa.String(200)),
        sa.Column("received_by", sa.String(200), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("transport", sa.String(64), nullable=False),
        sa.Column("storage_path", sa.Text),
        sa.Column("parser_name", sa.String(64)),
        sa.Column("parser_version", sa.String(32)),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'received'")),
        sa.Column("records_received", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("records_parsed", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("records_rejected", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("error_detail", sa.Text),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("completed_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingest_batches")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f("fk_ingest_batches_operator_id")),
        sa.UniqueConstraint("data_kind", "sha256", name=op.f("uq_ingest_batches_data_kind_sha256")),
        sa.CheckConstraint(f"sha256 ~ '{SHA256_RE}'", name=op.f("ck_ingest_batches_sha256_format")),
        sa.CheckConstraint("source_kind IN ('file', 'flow_collector')", name=op.f("ck_ingest_batches_source_kind")),
        sa.CheckConstraint("data_kind IN " + str(DATA_KINDS), name=op.f("ck_ingest_batches_data_kind")),
        sa.CheckConstraint("status IN " + str(BATCH_STATUSES), name=op.f("ck_ingest_batches_status")),
        sa.CheckConstraint(
            "source_kind <> 'file' OR original_filename IS NOT NULL", name=op.f("ck_ingest_batches_file_has_name")
        ),
        sa.CheckConstraint(
            "file_size_bytes IS NULL OR file_size_bytes >= 0", name=op.f("ck_ingest_batches_file_size_nonneg")
        ),
        sa.CheckConstraint(
            "records_received >= 0 AND records_parsed >= 0 AND records_rejected >= 0",
            name=op.f("ck_ingest_batches_counts_nonneg"),
        ),
        sa.CheckConstraint(
            "status <> 'completed' OR records_received = records_parsed + records_rejected",
            name=op.f("ck_ingest_batches_completed_counts_balance"),
        ),
        sa.CheckConstraint(
            "completed_at IS NULL OR completed_at >= received_at", name=op.f("ck_ingest_batches_completed_after_received")
        ),
        sa.CheckConstraint(
            "status NOT IN ('completed', 'failed') OR completed_at IS NOT NULL",
            name=op.f("ck_ingest_batches_terminal_has_time"),
        ),
    )
    op.create_index("ix_ingest_batches_operator_id_received_at", "ingest_batches", ["operator_id", "received_at"])

    # Custody guard: custody fields never change, parser identity is set once, status follows the
    # allowed transitions, terminal batches are frozen, and custody records are never deleted.
    op.execute(
        """
        CREATE FUNCTION ipdr_ingest_batches_guard() RETURNS trigger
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
            IF NEW.id IS DISTINCT FROM OLD.id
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
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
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
    )
    op.execute(
        "CREATE TRIGGER trg_ingest_batches_guard BEFORE UPDATE OR DELETE ON ingest_batches "
        "FOR EACH ROW EXECUTE FUNCTION ipdr_ingest_batches_guard()"
    )

    op.create_table(
        "ingest_rejects",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_record_ref", sa.String(200), nullable=False),
        sa.Column("reason_code", sa.String(64), nullable=False),
        sa.Column("reason_detail", sa.Text, nullable=False),
        sa.Column("raw_excerpt", sa.Text),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ingest_rejects")),
        sa.ForeignKeyConstraint(["batch_id"], ["ingest_batches.id"], name=op.f("fk_ingest_rejects_batch_id")),
        sa.CheckConstraint(r"reason_code ~ '^[a-z0-9_]{1,64}$'", name=op.f("ck_ingest_rejects_reason_code_format")),
        sa.CheckConstraint(
            "raw_excerpt IS NULL OR length(raw_excerpt) <= 2000", name=op.f("ck_ingest_rejects_raw_excerpt_len")
        ),
    )
    op.create_index("ix_ingest_rejects_batch_id", "ingest_rejects", ["batch_id"])
    op.execute(
        "CREATE TRIGGER trg_ingest_rejects_append_only BEFORE UPDATE ON ingest_rejects FOR EACH ROW "
        "EXECUTE FUNCTION ipdr_reject_modification('rejects are append-only evidence of parsing')"
    )

    _grant("SELECT, INSERT, UPDATE", "ingest_batches")
    _grant("SELECT, INSERT", "ingest_rejects")


def downgrade() -> None:
    op.drop_table("ingest_rejects")
    op.drop_table("ingest_batches")
    op.execute("DROP FUNCTION ipdr_ingest_batches_guard()")
