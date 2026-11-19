"""Phase 0: d3_file_object and d3_event_outbox with immutability guards and least privilege.

Revision ID: 0001_phase0
Revises:
Create Date: 2026-11-06
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001_phase0"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "cdr_d3"
APP_ROLE = "d3_app"

FILE_GUARD_SQL = """
CREATE FUNCTION cdr_d3.d3_file_object_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: d3_file_object rows cannot be deleted (file_id=%)',
            OLD.file_id;
    END IF;

    IF OLD.status IN ('final', 'rejected_content', 'rejected_malware', 'failed') THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: file object % is in terminal status %',
            OLD.file_id, OLD.status;
    END IF;

    IF NEW.file_id IS DISTINCT FROM OLD.file_id
       OR NEW.purpose IS DISTINCT FROM OLD.purpose
       OR NEW.case_id IS DISTINCT FROM OLD.case_id
       OR NEW.original_file_name IS DISTINCT FROM OLD.original_file_name
       OR NEW.declared_media_type IS DISTINCT FROM OLD.declared_media_type
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: identity columns of file object % cannot change',
            OLD.file_id;
    END IF;

    -- Write-once columns: may be set from NULL, never changed afterwards.
    IF (OLD.content_sha256 IS NOT NULL AND NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256)
       OR (OLD.ciphertext_sha256 IS NOT NULL
           AND NEW.ciphertext_sha256 IS DISTINCT FROM OLD.ciphertext_sha256)
       OR (OLD.size_bytes IS NOT NULL AND NEW.size_bytes IS DISTINCT FROM OLD.size_bytes)
       OR (OLD.storage_path IS NOT NULL AND NEW.storage_path IS DISTINCT FROM OLD.storage_path)
       OR (OLD.key_version IS NOT NULL AND NEW.key_version IS DISTINCT FROM OLD.key_version)
       OR (OLD.encryption_format IS NOT NULL
           AND NEW.encryption_format IS DISTINCT FROM OLD.encryption_format)
       OR (OLD.detected_media_type IS NOT NULL
           AND NEW.detected_media_type IS DISTINCT FROM OLD.detected_media_type) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: write-once columns of file object % cannot change',
            OLD.file_id;
    END IF;

    IF NEW.finalized_at IS DISTINCT FROM OLD.finalized_at
       OR NEW.status_changed_at IS DISTINCT FROM OLD.status_changed_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: lifecycle timestamps are set by the database only';
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'staging'
             AND NEW.status IN ('quarantined', 'final', 'rejected_content', 'failed'))
            OR (OLD.status = 'quarantined'
             AND NEW.status IN ('final', 'rejected_content', 'rejected_malware', 'failed'))
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: file object % cannot move from % to %',
                OLD.file_id, OLD.status, NEW.status;
        END IF;
        NEW.status_changed_at := now();
        IF NEW.status = 'final' THEN
            NEW.finalized_at := now();
        END IF;
    END IF;

    RETURN NEW;
END;
$$;
"""

OUTBOX_GUARD_SQL = """
CREATE FUNCTION cdr_d3.d3_event_outbox_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox events cannot be deleted (event_id=%)',
            OLD.event_id;
    END IF;

    IF NEW.outbox_id IS DISTINCT FROM OLD.outbox_id
       OR NEW.event_id IS DISTINCT FROM OLD.event_id
       OR NEW.event_kind IS DISTINCT FROM OLD.event_kind
       OR NEW.aggregate_key IS DISTINCT FROM OLD.aggregate_key
       OR NEW.sequence_no IS DISTINCT FROM OLD.sequence_no
       OR NEW.payload IS DISTINCT FROM OLD.payload
       OR NEW.payload_sha256 IS DISTINCT FROM OLD.payload_sha256
       OR NEW.occurred_at IS DISTINCT FROM OLD.occurred_at
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox event % content cannot change', OLD.event_id;
    END IF;

    IF NEW.attempts < OLD.attempts THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox attempt count cannot decrease (event %)',
            OLD.event_id;
    END IF;

    IF OLD.status = 'delivered' THEN
        IF NEW.status <> 'delivered'
           OR NEW.attempts IS DISTINCT FROM OLD.attempts
           OR NEW.receipt_id IS DISTINCT FROM OLD.receipt_id
           OR NEW.delivered_at IS DISTINCT FROM OLD.delivered_at
           OR NEW.last_error IS DISTINCT FROM OLD.last_error
           OR NEW.next_attempt_at IS DISTINCT FROM OLD.next_attempt_at
           OR (OLD.reconciled_at IS NOT NULL
               AND NEW.reconciled_at IS DISTINCT FROM OLD.reconciled_at) THEN
            RAISE EXCEPTION 'D3_IMMUTABLE: delivered event % can only be marked reconciled once',
                OLD.event_id;
        END IF;
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'pending' AND NEW.status IN ('retrying', 'delivered', 'dead_letter'))
            OR (OLD.status = 'retrying' AND NEW.status IN ('delivered', 'dead_letter'))
            OR (OLD.status = 'dead_letter' AND NEW.status = 'pending')
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: outbox event % cannot move from % to %',
                OLD.event_id, OLD.status, NEW.status;
        END IF;
    END IF;

    RETURN NEW;
END;
$$;
"""

NO_TRUNCATE_SQL = """
CREATE FUNCTION cdr_d3.d3_forbid_truncate() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: TRUNCATE of %.% is not allowed', TG_TABLE_SCHEMA, TG_TABLE_NAME;
END;
$$;
"""


def upgrade() -> None:
    op.create_table(
        "d3_file_object",
        sa.Column("file_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(32), nullable=False),
        sa.Column("status", sa.String(24), server_default="staging", nullable=False),
        sa.Column("case_id", sa.String(64), nullable=True),
        sa.Column("original_file_name", sa.String(255), nullable=True),
        sa.Column("declared_media_type", sa.String(100), nullable=True),
        sa.Column("detected_media_type", sa.String(100), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("content_sha256", sa.CHAR(64), nullable=True),
        sa.Column("ciphertext_sha256", sa.CHAR(64), nullable=True),
        sa.Column("storage_path", sa.Text(), nullable=True),
        sa.Column("key_version", sa.String(64), nullable=True),
        sa.Column("encryption_format", sa.String(16), nullable=True),
        sa.Column("scan_status", sa.String(24), nullable=True),
        sa.Column("scan_details", postgresql.JSONB(), nullable=True),
        sa.Column("rejection_reason", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(64), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column(
            "status_changed_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("finalized_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("file_id", name=op.f("pk_d3_file_object")),
        sa.CheckConstraint(
            "purpose IN ('tower_source', 'report')", name=op.f("ck_d3_file_object_purpose_valid")
        ),
        sa.CheckConstraint(
            "status IN ('staging', 'quarantined', 'final', 'rejected_content',"
            " 'rejected_malware', 'failed')",
            name=op.f("ck_d3_file_object_status_valid"),
        ),
        sa.CheckConstraint(
            "scan_status IS NULL OR scan_status IN ('not_required', 'pending', 'clean',"
            " 'detected', 'error')",
            name=op.f("ck_d3_file_object_scan_status_valid"),
        ),
        sa.CheckConstraint(
            "content_sha256 IS NULL OR content_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_d3_file_object_content_sha256_hex"),
        ),
        sa.CheckConstraint(
            "ciphertext_sha256 IS NULL OR ciphertext_sha256 ~ '^[0-9a-f]{64}$'",
            name=op.f("ck_d3_file_object_ciphertext_sha256_hex"),
        ),
        sa.CheckConstraint(
            "size_bytes IS NULL OR size_bytes >= 0",
            name=op.f("ck_d3_file_object_size_non_negative"),
        ),
        sa.CheckConstraint(
            "status <> 'final' OR (content_sha256 IS NOT NULL AND ciphertext_sha256 IS NOT NULL"
            " AND size_bytes IS NOT NULL AND storage_path IS NOT NULL"
            " AND key_version IS NOT NULL AND encryption_format IS NOT NULL"
            " AND finalized_at IS NOT NULL)",
            name=op.f("ck_d3_file_object_final_is_complete"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_d3_file_object_purpose_status", "d3_file_object", ["purpose", "status"], schema=SCHEMA
    )
    op.create_index(
        "ix_d3_file_object_content_sha256", "d3_file_object", ["content_sha256"], schema=SCHEMA
    )
    op.create_index(
        "ix_d3_file_object_status_created_at",
        "d3_file_object",
        ["status", "created_at"],
        schema=SCHEMA,
    )

    op.create_table(
        "d3_event_outbox",
        sa.Column("outbox_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("event_kind", sa.String(8), nullable=False),
        sa.Column("aggregate_key", sa.String(128), nullable=False),
        sa.Column("sequence_no", sa.BigInteger(), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column("payload_sha256", sa.CHAR(64), nullable=False),
        sa.Column("status", sa.String(16), server_default="pending", nullable=False),
        sa.Column("attempts", sa.Integer(), server_default=sa.text("0"), nullable=False),
        sa.Column(
            "next_attempt_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("receipt_id", sa.String(128), nullable=True),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reconciled_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("outbox_id", name=op.f("pk_d3_event_outbox")),
        sa.UniqueConstraint("event_id", name=op.f("uq_d3_event_outbox_event_id")),
        sa.UniqueConstraint(
            "aggregate_key",
            "sequence_no",
            name=op.f("uq_d3_event_outbox_aggregate_key_sequence_no"),
        ),
        sa.CheckConstraint(
            "event_kind IN ('audit', 'custody')", name=op.f("ck_d3_event_outbox_event_kind_valid")
        ),
        sa.CheckConstraint(
            "status IN ('pending', 'retrying', 'delivered', 'dead_letter')",
            name=op.f("ck_d3_event_outbox_status_valid"),
        ),
        sa.CheckConstraint(
            "payload_sha256 ~ '^[0-9a-f]{64}$'", name=op.f("ck_d3_event_outbox_payload_sha256_hex")
        ),
        sa.CheckConstraint("sequence_no >= 1", name=op.f("ck_d3_event_outbox_sequence_positive")),
        sa.CheckConstraint("attempts >= 0", name=op.f("ck_d3_event_outbox_attempts_non_negative")),
        sa.CheckConstraint(
            "status <> 'delivered' OR (delivered_at IS NOT NULL AND receipt_id IS NOT NULL)",
            name=op.f("ck_d3_event_outbox_delivered_has_receipt"),
        ),
        sa.CheckConstraint(
            "reconciled_at IS NULL OR status = 'delivered'",
            name=op.f("ck_d3_event_outbox_reconciled_only_delivered"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_d3_event_outbox_due",
        "d3_event_outbox",
        ["next_attempt_at"],
        schema=SCHEMA,
        postgresql_where=sa.text("status IN ('pending', 'retrying')"),
    )
    op.create_index(
        "ix_d3_event_outbox_status_created_at",
        "d3_event_outbox",
        ["status", "created_at"],
        schema=SCHEMA,
    )

    # Immutability guards (apply to every role, including the owner).
    op.execute(FILE_GUARD_SQL)
    op.execute(OUTBOX_GUARD_SQL)
    op.execute(NO_TRUNCATE_SQL)
    op.execute(
        "CREATE TRIGGER trg_d3_file_object_guard BEFORE UPDATE OR DELETE ON cdr_d3.d3_file_object"
        " FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_file_object_guard()"
    )
    op.execute(
        "CREATE TRIGGER trg_d3_file_object_no_truncate BEFORE TRUNCATE ON cdr_d3.d3_file_object"
        " FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate()"
    )
    op.execute(
        "CREATE TRIGGER trg_d3_event_outbox_guard BEFORE UPDATE OR DELETE"
        " ON cdr_d3.d3_event_outbox FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_event_outbox_guard()"
    )
    op.execute(
        "CREATE TRIGGER trg_d3_event_outbox_no_truncate BEFORE TRUNCATE"
        " ON cdr_d3.d3_event_outbox FOR EACH STATEMENT"
        " EXECUTE FUNCTION cdr_d3.d3_forbid_truncate()"
    )

    # Least privilege for the runtime role: no DELETE / TRUNCATE; column-limited UPDATE.
    op.execute(f"REVOKE ALL ON cdr_d3.d3_file_object FROM PUBLIC, {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON cdr_d3.d3_file_object TO {APP_ROLE}")
    op.execute(
        "GRANT UPDATE (status, detected_media_type, size_bytes, content_sha256,"
        " ciphertext_sha256, storage_path, key_version, encryption_format, scan_status,"
        f" scan_details, rejection_reason) ON cdr_d3.d3_file_object TO {APP_ROLE}"
    )
    op.execute(f"REVOKE ALL ON cdr_d3.d3_event_outbox FROM PUBLIC, {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON cdr_d3.d3_event_outbox TO {APP_ROLE}")
    op.execute(
        "GRANT UPDATE (status, attempts, next_attempt_at, last_error, receipt_id, delivered_at,"
        f" reconciled_at) ON cdr_d3.d3_event_outbox TO {APP_ROLE}"
    )
    op.execute(f"GRANT USAGE ON SEQUENCE cdr_d3.d3_event_outbox_outbox_id_seq TO {APP_ROLE}")
    op.execute(f"GRANT SELECT ON cdr_d3.alembic_version TO {APP_ROLE}")


def downgrade() -> None:
    op.drop_table("d3_event_outbox", schema=SCHEMA)
    op.drop_table("d3_file_object", schema=SCHEMA)
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_event_outbox_guard()")
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_file_object_guard()")
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_forbid_truncate()")
