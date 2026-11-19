"""Phase 0 Step 5: quarantine and manual review columns; no automatic release at DB level.

Adds to d3_file_object: quarantine_reason, validation_report, review_status, reviewed_by,
reviewed_at, review_note. Extends scan_status with unavailable/timeout/inconclusive.
Replaces the guard trigger function with additional rules (all roles):

* review decisions are write-once; review_status transitions are restricted;
* quarantined -> final only with review_status release_approved/released, a reviewer
  different from the uploader, and scan_status 'clean'  (no automatic release);
* staging -> final is refused for uploaded purposes (they must pass quarantine);
* quarantined -> rejected_malware requires scan_status 'detected'.

Revision ID: 0002_phase0
Revises: 0001_phase0
Create Date: 2026-11-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0002_phase0"
down_revision: str | Sequence[str] | None = "0001_phase0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "cdr_d3"
TABLE = "d3_file_object"

SCAN_V1 = "'not_required', 'pending', 'clean', 'detected', 'error'"
SCAN_V2 = SCAN_V1 + ", 'unavailable', 'timeout', 'inconclusive'"

GUARD_V2 = """
CREATE OR REPLACE FUNCTION cdr_d3.d3_file_object_guard() RETURNS trigger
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

    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at)
       OR (OLD.review_note IS NOT NULL AND NEW.review_note IS DISTINCT FROM OLD.review_note) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: the review decision of file object % cannot change',
            OLD.file_id;
    END IF;

    IF NEW.finalized_at IS DISTINCT FROM OLD.finalized_at
       OR NEW.status_changed_at IS DISTINCT FROM OLD.status_changed_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: lifecycle timestamps are set by the database only';
    END IF;

    IF NEW.review_status IS DISTINCT FROM OLD.review_status THEN
        IF NOT (
            (OLD.review_status IS NULL AND NEW.review_status = 'pending')
            OR (OLD.review_status = 'pending'
                AND NEW.review_status IN ('release_approved', 'rejected'))
            OR (OLD.review_status = 'release_approved' AND NEW.review_status = 'released')
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: review of % cannot move from % to %',
                OLD.file_id, OLD.review_status, NEW.review_status;
        END IF;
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

        IF OLD.status = 'staging' AND NEW.status = 'final' AND NEW.purpose <> 'report' THEN
            RAISE EXCEPTION 'D3_RELEASE_DENIED: uploaded file % must pass quarantine',
                OLD.file_id;
        END IF;

        IF OLD.status = 'quarantined' AND NEW.status = 'final' AND (
            NEW.review_status IS NULL
            OR NEW.review_status NOT IN ('release_approved', 'released')
            OR NEW.reviewed_by IS NULL
            OR NEW.reviewed_by = NEW.created_by
            OR NEW.scan_status IS DISTINCT FROM 'clean'
        ) THEN
            RAISE EXCEPTION 'D3_RELEASE_DENIED: file % requires a clean scan and an approved '
                'manual review by a different user', OLD.file_id;
        END IF;

        IF NEW.status = 'rejected_malware' AND NEW.scan_status IS DISTINCT FROM 'detected' THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: malware rejection of % requires a detected '
                'scan result', OLD.file_id;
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

NEW_COLUMNS = (
    "quarantine_reason",
    "validation_report",
    "review_status",
    "reviewed_by",
    "reviewed_at",
    "review_note",
)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("quarantine_reason", sa.String(64)), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("validation_report", postgresql.JSONB()), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("review_status", sa.String(24)), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("reviewed_by", sa.String(64)), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("reviewed_at", sa.DateTime(timezone=True)), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("review_note", sa.Text()), schema=SCHEMA)
    op.create_check_constraint(
        op.f("ck_d3_file_object_review_status_valid"),
        TABLE,
        "review_status IS NULL OR review_status IN ('pending', 'release_approved', 'released',"
        " 'rejected')",
        schema=SCHEMA,
    )
    op.drop_constraint(
        op.f("ck_d3_file_object_scan_status_valid"), TABLE, schema=SCHEMA, type_="check"
    )
    op.create_check_constraint(
        op.f("ck_d3_file_object_scan_status_valid"),
        TABLE,
        f"scan_status IS NULL OR scan_status IN ({SCAN_V2})",
        schema=SCHEMA,
    )
    op.execute(GUARD_V2)
    op.execute(f"GRANT UPDATE ({', '.join(NEW_COLUMNS)}) ON cdr_d3.d3_file_object TO d3_app")


def _guard_v1_sql() -> str:
    """The exact 0001 guard function definition (single source of truth)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("0001_phase0_file_object_and_outbox.py")
    spec = importlib.util.spec_from_file_location("d3_migration_0001", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.FILE_GUARD_SQL


STEP5_DATA_SQL = (
    "SELECT count(*) FROM cdr_d3.d3_file_object WHERE review_status IS NOT NULL"
    " OR reviewed_by IS NOT NULL OR quarantine_reason IS NOT NULL"
    " OR validation_report IS NOT NULL OR scan_status IN ('unavailable', 'timeout', 'inconclusive')"
)


def _data_loss_allowed() -> bool:
    from alembic import context

    x_args = context.get_x_argument(as_dictionary=True)
    return (
        x_args.get("allow_data_loss") == "true"
        or context.config.attributes.get("allow_data_loss") is True
    )


def downgrade() -> None:
    # Downgrading drops review decisions and quarantine metadata (evidence-relevant). Refuse
    # when such data exists unless explicitly authorised:  alembic -x allow_data_loss=true
    rows = op.get_bind().exec_driver_sql(STEP5_DATA_SQL).scalar()
    if rows and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0002_phase0: {rows} file record(s) hold quarantine/review "
            "data that would be discarded. Re-run with -x allow_data_loss=true only if this "
            "loss is authorised."
        )
    op.execute("DROP TRIGGER IF EXISTS trg_d3_file_object_guard ON cdr_d3.d3_file_object")
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_file_object_guard()")
    op.execute(_guard_v1_sql())
    op.execute(
        "CREATE TRIGGER trg_d3_file_object_guard BEFORE UPDATE OR DELETE ON cdr_d3.d3_file_object"
        " FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_file_object_guard()"
    )
    op.drop_constraint(
        op.f("ck_d3_file_object_scan_status_valid"), TABLE, schema=SCHEMA, type_="check"
    )
    # NOT VALID: existing (immutable) rows may hold Step 5 scan values; they are not rewritten.
    op.execute(
        "ALTER TABLE cdr_d3.d3_file_object ADD CONSTRAINT ck_d3_file_object_scan_status_valid"
        f" CHECK (scan_status IS NULL OR scan_status IN ({SCAN_V1})) NOT VALID"
    )
    op.drop_constraint(
        op.f("ck_d3_file_object_review_status_valid"), TABLE, schema=SCHEMA, type_="check"
    )
    for column in reversed(NEW_COLUMNS):
        op.drop_column(TABLE, column, schema=SCHEMA)
