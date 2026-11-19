"""Phase 0 Step 6: outbox delivery leases, replay accounting and the delivery log.

d3_event_outbox:
* new status ``processing`` (claimed by a dispatcher under a time-limited lease);
* new delivery-state columns: lease_owner, lease_token, lease_expires_at, last_attempt_at,
  last_error_code, attempts_at_replay;
* check constraint: lease columns are set exactly while ``processing``;
* guard trigger v3 (all roles): event content stays immutable; new transitions; replay
  accounting only on a manual dead_letter -> pending replay; delivered rows stay frozen.

New append-only table d3_outbox_delivery_log (one row per delivery attempt outcome, lease
expiry, manual replay, reconciliation confirmation or redelivery). No UPDATE/DELETE/TRUNCATE.

Revision ID: 0003_phase0
Revises: 0002_phase0
Create Date: 2026-11-07
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003_phase0"
down_revision: str | Sequence[str] | None = "0002_phase0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SCHEMA = "cdr_d3"
TABLE = "d3_event_outbox"
LOG = "d3_outbox_delivery_log"
APP_ROLE = "d3_app"

STATUS_V1 = "'pending', 'retrying', 'delivered', 'dead_letter'"
STATUS_V2 = STATUS_V1 + ", 'processing'"

NEW_COLUMNS = (
    "lease_owner",
    "lease_token",
    "lease_expires_at",
    "last_attempt_at",
    "last_error_code",
    "attempts_at_replay",
)

OUTBOX_GUARD_V3 = """
CREATE OR REPLACE FUNCTION cdr_d3.d3_event_outbox_guard() RETURNS trigger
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

    IF NEW.attempts_at_replay IS DISTINCT FROM OLD.attempts_at_replay
       AND NOT (OLD.status = 'dead_letter' AND NEW.status = 'pending'
                AND NEW.attempts_at_replay = NEW.attempts) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: replay accounting of event % changes only on a manual'
            ' replay', OLD.event_id;
    END IF;

    IF OLD.status = 'delivered' THEN
        IF NEW.status <> 'delivered'
           OR NEW.attempts IS DISTINCT FROM OLD.attempts
           OR NEW.receipt_id IS DISTINCT FROM OLD.receipt_id
           OR NEW.delivered_at IS DISTINCT FROM OLD.delivered_at
           OR NEW.last_error IS DISTINCT FROM OLD.last_error
           OR NEW.last_error_code IS DISTINCT FROM OLD.last_error_code
           OR NEW.last_attempt_at IS DISTINCT FROM OLD.last_attempt_at
           OR NEW.next_attempt_at IS DISTINCT FROM OLD.next_attempt_at
           OR NEW.lease_owner IS DISTINCT FROM OLD.lease_owner
           OR NEW.lease_token IS DISTINCT FROM OLD.lease_token
           OR NEW.lease_expires_at IS DISTINCT FROM OLD.lease_expires_at
           OR (OLD.reconciled_at IS NOT NULL
               AND NEW.reconciled_at IS DISTINCT FROM OLD.reconciled_at) THEN
            RAISE EXCEPTION 'D3_IMMUTABLE: delivered event % can only be marked reconciled once',
                OLD.event_id;
        END IF;
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'pending'
             AND NEW.status IN ('processing', 'retrying', 'delivered', 'dead_letter'))
            OR (OLD.status = 'processing'
             AND NEW.status IN ('retrying', 'delivered', 'dead_letter'))
            OR (OLD.status = 'retrying'
             AND NEW.status IN ('processing', 'delivered', 'dead_letter'))
            OR (OLD.status = 'dead_letter' AND NEW.status IN ('pending', 'delivered'))
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: outbox event % cannot move from % to %',
                OLD.event_id, OLD.status, NEW.status;
        END IF;
    END IF;

    -- A new claim (or the re-claim of an expired lease) must count as an attempt.
    IF NEW.status = 'processing'
       AND NEW.lease_token IS DISTINCT FROM OLD.lease_token
       AND NEW.attempts <> OLD.attempts + 1 THEN
        RAISE EXCEPTION 'D3_INVALID_TRANSITION: claiming event % must add exactly one attempt',
            OLD.event_id;
    END IF;

    RETURN NEW;
END;
$$;
"""

LOG_GUARD_SQL = """
CREATE FUNCTION cdr_d3.d3_outbox_delivery_log_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: the outbox delivery log is append-only';
END;
$$;
"""

STEP6_DATA_SQL = (
    "SELECT (SELECT count(*) FROM cdr_d3.d3_event_outbox WHERE status = 'processing'"
    " OR last_error_code IS NOT NULL OR attempts_at_replay <> 0 OR last_attempt_at IS NOT NULL)"
    " + (SELECT count(*) FROM cdr_d3.d3_outbox_delivery_log)"
)


def upgrade() -> None:
    op.add_column(TABLE, sa.Column("lease_owner", sa.String(128), nullable=True), schema=SCHEMA)
    op.add_column(TABLE, sa.Column("lease_token", sa.Uuid(), nullable=True), schema=SCHEMA)
    op.add_column(
        TABLE,
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(
        TABLE,
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
        schema=SCHEMA,
    )
    op.add_column(TABLE, sa.Column("last_error_code", sa.String(32), nullable=True), schema=SCHEMA)
    op.add_column(
        TABLE,
        sa.Column("attempts_at_replay", sa.Integer(), server_default=sa.text("0"), nullable=False),
        schema=SCHEMA,
    )
    op.drop_constraint(op.f("ck_d3_event_outbox_status_valid"), TABLE, schema=SCHEMA, type_="check")
    op.create_check_constraint(
        op.f("ck_d3_event_outbox_status_valid"), TABLE, f"status IN ({STATUS_V2})", schema=SCHEMA
    )
    op.create_check_constraint(
        op.f("ck_d3_event_outbox_lease_consistent"),
        TABLE,
        "(status = 'processing' AND lease_owner IS NOT NULL AND lease_token IS NOT NULL"
        " AND lease_expires_at IS NOT NULL) OR (status <> 'processing' AND lease_owner IS NULL"
        " AND lease_token IS NULL AND lease_expires_at IS NULL)",
        schema=SCHEMA,
    )
    op.create_check_constraint(
        op.f("ck_d3_event_outbox_replay_within_attempts"),
        TABLE,
        "attempts_at_replay >= 0 AND attempts_at_replay <= attempts",
        schema=SCHEMA,
    )
    op.create_index(
        "ix_d3_event_outbox_lease_expires_at",
        TABLE,
        ["lease_expires_at"],
        schema=SCHEMA,
        postgresql_where=sa.text("status = 'processing'"),
    )
    op.create_index(
        "ix_d3_event_outbox_order",
        TABLE,
        ["aggregate_key", "event_kind", "sequence_no"],
        schema=SCHEMA,
    )

    op.create_table(
        LOG,
        sa.Column("log_id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("outbox_id", sa.BigInteger(), nullable=False),
        sa.Column("event_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.String(24), nullable=False),
        sa.Column("outcome", sa.String(24), nullable=False),
        sa.Column("attempt_no", sa.Integer(), nullable=True),
        sa.Column("error_code", sa.String(32), nullable=True),
        sa.Column("worker_id", sa.String(128), nullable=True),
        sa.Column("actor", sa.String(64), nullable=True),
        sa.Column("note", sa.String(500), nullable=True),
        sa.Column("receipt_id", sa.String(128), nullable=True),
        sa.Column(
            "recorded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.PrimaryKeyConstraint("log_id", name=op.f("pk_d3_outbox_delivery_log")),
        sa.ForeignKeyConstraint(
            ["outbox_id"],
            ["cdr_d3.d3_event_outbox.outbox_id"],
            name=op.f("fk_d3_outbox_delivery_log_outbox_id_d3_event_outbox"),
        ),
        sa.CheckConstraint(
            "action IN ('delivery', 'lease_expired', 'manual_replay', 'reconcile_confirm',"
            " 'redelivery', 'integrity_check')",
            name=op.f("ck_d3_outbox_delivery_log_action_valid"),
        ),
        sa.CheckConstraint(
            "action <> 'manual_replay' OR (actor IS NOT NULL AND note IS NOT NULL)",
            name=op.f("ck_d3_outbox_delivery_log_replay_has_actor_and_note"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_d3_outbox_delivery_log_event_id", LOG, ["event_id", "log_id"], schema=SCHEMA
    )

    op.execute(OUTBOX_GUARD_V3)
    op.execute(LOG_GUARD_SQL)
    op.execute(
        "CREATE TRIGGER trg_d3_outbox_delivery_log_guard BEFORE UPDATE OR DELETE"
        " ON cdr_d3.d3_outbox_delivery_log FOR EACH ROW"
        " EXECUTE FUNCTION cdr_d3.d3_outbox_delivery_log_guard()"
    )
    op.execute(
        "CREATE TRIGGER trg_d3_outbox_delivery_log_no_truncate BEFORE TRUNCATE"
        " ON cdr_d3.d3_outbox_delivery_log FOR EACH STATEMENT"
        " EXECUTE FUNCTION cdr_d3.d3_forbid_truncate()"
    )

    op.execute(
        "GRANT UPDATE (lease_owner, lease_token, lease_expires_at, last_attempt_at,"
        f" last_error_code, attempts_at_replay) ON cdr_d3.d3_event_outbox TO {APP_ROLE}"
    )
    op.execute(f"REVOKE ALL ON cdr_d3.d3_outbox_delivery_log FROM PUBLIC, {APP_ROLE}")
    op.execute(f"GRANT SELECT, INSERT ON cdr_d3.d3_outbox_delivery_log TO {APP_ROLE}")
    op.execute(f"GRANT USAGE ON SEQUENCE cdr_d3.d3_outbox_delivery_log_log_id_seq TO {APP_ROLE}")


def _guard_v1_sql() -> str:
    """The exact 0001 outbox guard definition (single source of truth)."""
    import importlib.util
    from pathlib import Path

    path = Path(__file__).with_name("0001_phase0_file_object_and_outbox.py")
    spec = importlib.util.spec_from_file_location("d3_migration_0001", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.OUTBOX_GUARD_SQL


def _data_loss_allowed() -> bool:
    from alembic import context

    x_args = context.get_x_argument(as_dictionary=True)
    return (
        x_args.get("allow_data_loss") == "true"
        or context.config.attributes.get("allow_data_loss") is True
    )


def downgrade() -> None:
    # Downgrading drops the delivery log and delivery state (evidence-relevant history).
    rows = op.get_bind().exec_driver_sql(STEP6_DATA_SQL).scalar()
    if rows and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0003_phase0: {rows} outbox row(s)/delivery log entries hold "
            "delivery history that would be discarded. Re-run with -x allow_data_loss=true "
            "only if this loss is authorised."
        )
    op.drop_table(LOG, schema=SCHEMA)
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_outbox_delivery_log_guard()")
    op.execute("DROP TRIGGER IF EXISTS trg_d3_event_outbox_guard ON cdr_d3.d3_event_outbox")
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.d3_event_outbox_guard()")
    op.execute(_guard_v1_sql())
    op.execute(
        "CREATE TRIGGER trg_d3_event_outbox_guard BEFORE UPDATE OR DELETE"
        " ON cdr_d3.d3_event_outbox FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_event_outbox_guard()"
    )
    op.drop_index("ix_d3_event_outbox_order", TABLE, schema=SCHEMA)
    op.drop_index("ix_d3_event_outbox_lease_expires_at", TABLE, schema=SCHEMA)
    op.drop_constraint(
        op.f("ck_d3_event_outbox_replay_within_attempts"), TABLE, schema=SCHEMA, type_="check"
    )
    op.drop_constraint(
        op.f("ck_d3_event_outbox_lease_consistent"), TABLE, schema=SCHEMA, type_="check"
    )
    op.drop_constraint(op.f("ck_d3_event_outbox_status_valid"), TABLE, schema=SCHEMA, type_="check")
    # NOT VALID: with authorised data loss, existing (immutable) rows may still be
    # 'processing'; they are not rewritten. Every processing row has last_attempt_at set, so
    # STEP6_DATA_SQL above already refuses that case unless allow_data_loss is given.
    op.execute(
        "ALTER TABLE cdr_d3.d3_event_outbox ADD CONSTRAINT ck_d3_event_outbox_status_valid"
        f" CHECK (status IN ({STATUS_V1})) NOT VALID"
    )
    for column in reversed(NEW_COLUMNS):
        op.drop_column(TABLE, column, schema=SCHEMA)
