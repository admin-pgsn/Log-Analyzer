"""Versioned, declarative parser definitions (SEC-17, Stage 2 part 1; ARCHITECTURE X-16).

* ``parser_definition``: one row per (name, version). It stores the operator, target table, format, the JSON
  spec and its SHA-256, and the author. Definitions are **append-only**: a change is a new version. UPDATE
  and DELETE are rejected by trigger, for the owner too.
* ``parser_activation``: the append-only lifecycle of a definition: ``tested`` (with the sample's SHA-256 and
  the result summary), ``activated``, ``retired``. The active version of a name is the one whose latest
  activated/retired event is ``activated``. The service enforces that a different person than the author
  activates it (README §B.18).
* ``ingest_batches``:
  * data kind ``custom``;
  * ``parser_definition_id``, required exactly for ``custom`` batches and set at intake;
  * custody guard v3: the pinned definition changes only on a retry (like the parser name and version since
    0006), so a fixed definition version can reload a failed batch.

Revision ID: 0012_parser_definitions
Revises: 0011_exports
Create Date: 2026-11-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0012_parser_definitions"
down_revision = "0011_exports"
branch_labels = None
depends_on = None

OLD_KINDS = ("ipdr_csv", "cgnat_log", "radius_acct", "cdr_csv", "netflow_v5", "netflow_v9", "ipfix", "sflow")
NEW_KINDS = OLD_KINDS + ("custom",)
SHA = "^[0-9a-f]{64}$"
NAME = "^[a-z][a-z0-9_]{2,40}$"
VERSION = r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$"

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


def _guard(with_definition: bool) -> str:
    definition_rule = """
    IF NOT is_retry AND NEW.parser_definition_id IS DISTINCT FROM OLD.parser_definition_id THEN
        RAISE EXCEPTION 'parser definition of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;""" if with_definition else ""
    return f"""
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
    END IF;{definition_rule}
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


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    op.create_table(
        "parser_definition",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.String(41), nullable=False),
        sa.Column("version", sa.String(16), nullable=False),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("target_table", sa.String(16), nullable=False),
        sa.Column("format", sa.String(16), nullable=False),
        sa.Column("spec", JSONB, nullable=False),
        sa.Column("spec_sha256", sa.String(64), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("created_by", sa.BigInteger),
        sa.Column("created_by_name", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parser_definition")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f("fk_parser_definition_operator_id")),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], name=op.f("fk_parser_definition_created_by")),
        sa.UniqueConstraint("name", "version", name=op.f("uq_parser_definition_name_version")),
        sa.CheckConstraint(f"name ~ '{NAME}'", name=op.f("ck_parser_definition_name_format")),
        sa.CheckConstraint(f"version ~ '{VERSION}'", name=op.f("ck_parser_definition_version_format")),
        sa.CheckConstraint("target_table IN ('ipdr_flow', 'cdr_record')", name=op.f("ck_parser_definition_target_table")),
        sa.CheckConstraint("format IN ('delimited', 'regex', 'json_lines')", name=op.f("ck_parser_definition_format")),
        sa.CheckConstraint("jsonb_typeof(spec) = 'object'", name=op.f("ck_parser_definition_spec_object")),
        sa.CheckConstraint(f"spec_sha256 ~ '{SHA}'", name=op.f("ck_parser_definition_spec_sha256_format")),
    )
    op.create_table(
        "parser_activation",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("definition_id", sa.BigInteger, nullable=False),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("actor_user_id", sa.BigInteger),
        sa.Column("actor_name", sa.String(64), nullable=False),
        sa.Column("at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.clock_timestamp()),
        sa.Column("sample_sha256", sa.String(64)),
        sa.Column("summary", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_parser_activation")),
        sa.ForeignKeyConstraint(["definition_id"], ["parser_definition.id"],
                                name=op.f("fk_parser_activation_definition_id")),
        sa.ForeignKeyConstraint(["actor_user_id"], ["app_user.id"], name=op.f("fk_parser_activation_actor_user_id")),
        sa.CheckConstraint("action IN ('tested', 'activated', 'retired')", name=op.f("ck_parser_activation_action")),
        sa.CheckConstraint(f"sample_sha256 IS NULL OR sample_sha256 ~ '{SHA}'",
                           name=op.f("ck_parser_activation_sample_sha256_format")),
        sa.CheckConstraint("action <> 'tested' OR sample_sha256 IS NOT NULL",
                           name=op.f("ck_parser_activation_tested_has_sample")),
        sa.CheckConstraint("jsonb_typeof(summary) = 'object'", name=op.f("ck_parser_activation_summary_object")),
    )
    op.create_index("ix_parser_activation_definition_id", "parser_activation", ["definition_id", "id"])
    for table, what in (("parser_definition", "parser definitions are append-only; publish a new version"),
                        ("parser_activation", "parser activation records are append-only")):
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE OR DELETE ON {table} FOR EACH ROW "
                   f"EXECUTE FUNCTION ipdr_reject_modification('{what}')")
        _grant("SELECT, INSERT", table)

    op.add_column("ingest_batches", sa.Column("parser_definition_id", sa.BigInteger))
    op.create_foreign_key(op.f("fk_ingest_batches_parser_definition_id"), "ingest_batches", "parser_definition",
                          ["parser_definition_id"], ["id"])
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(NEW_KINDS))
    op.create_check_constraint(op.f("ck_ingest_batches_custom_has_definition"), "ingest_batches",
                               "(data_kind = 'custom') = (parser_definition_id IS NOT NULL)")
    op.execute(_guard(with_definition=True))


def downgrade() -> None:
    op.execute(_guard(with_definition=False))
    op.drop_constraint(op.f("ck_ingest_batches_custom_has_definition"), "ingest_batches", type_="check")
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(OLD_KINDS))
    op.drop_constraint(op.f("fk_ingest_batches_parser_definition_id"), "ingest_batches", type_="foreignkey")
    op.drop_column("ingest_batches", "parser_definition_id")
    op.drop_table("parser_activation")
    op.drop_table("parser_definition")
