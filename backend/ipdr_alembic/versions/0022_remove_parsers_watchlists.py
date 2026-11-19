"""Remove the parser builder and the analyst watchlists completely (owner request 2026-11-11, section E16).

* **Parser builder (SEC-17):** drops ``parser_activation`` and ``parser_definition``, the column
  ``ingest_batches.parser_definition_id`` with its foreign key and CHECK ``custom_has_definition``, and the data kind
  ``custom``. Refused if any batch of kind ``custom`` exists (custody records are permanent and could not stay
  consistent). Custody guard v5 = v4 (0020) without the parser-definition rules.
* **Watchlists (SEC-23):** deletes the watchlist data: every ``ti_feed_snapshot`` whose feed name starts with ``wl_``,
  its indicators and their threat-intel matches. ``ti_indicator`` rows are otherwise never deleted
  (``trg_ti_indicator_guard``), so the guard is disabled for this one statement inside the migration transaction and
  enabled again. Feeds, their indicators and matches are untouched. The audit ledger keeps the history.

Downgrade recreates the empty parser tables, the column and the constraints (as at 0021); deleted watchlist data
cannot be restored.

Revision ID: 0022_remove_parsers_watchlists
Revises: 0021_masking_off
Create Date: 2026-11-11
"""
from __future__ import annotations

import importlib.util
from pathlib import Path

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0022_remove_parsers_watchlists"
down_revision = "0021_masking_off"
branch_labels = None
depends_on = None

KINDS_0021 = ("ipdr_csv", "cgnat_log", "radius_acct", "cdr_csv", "netflow_v5", "netflow_v9", "ipfix", "sflow", "custom",
              "pgw_cdr", "case_workbook")
KINDS_0022 = tuple(k for k in KINDS_0021 if k != "custom")
SHA = "^[0-9a-f]{64}$"
NAME = "^[a-z][a-z0-9_]{2,40}$"
VERSION = r"^(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})\.(0|[1-9][0-9]{0,3})$"
TARGETS = "('ipdr_flow', 'cdr_record', 'nat_translation', 'aaa_session')"          # as after 0013
FORMATS = "('delimited', 'regex', 'json_lines', 'attribute_blocks', 'xml')"          # as after 0018


def _guard_v4() -> str:
    """The custody guard of 0020 (with the parser-definition rules), loaded from that revision's file."""
    spec = importlib.util.spec_from_file_location("rev_0020", Path(__file__).with_name("0020_batch_delete.py"))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod._guard(True)


def _guard_v5() -> str:
    g = _guard_v4()
    rule = """
    IF NOT is_retry AND NEW.parser_definition_id IS DISTINCT FROM OLD.parser_definition_id THEN
        RAISE EXCEPTION 'parser definition of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;"""
    field = "\n               OR NEW.parser_definition_id IS DISTINCT FROM OLD.parser_definition_id"
    assert g.count(rule) == 1 and g.count(field) == 1, "custody guard v4 changed: update 0022"
    return g.replace(rule, "").replace(field, "")


def upgrade() -> None:
    conn = op.get_bind()
    n = conn.execute(sa.text("SELECT count(*) FROM ingest_batches WHERE data_kind = 'custom'")).scalar()
    if n:
        raise RuntimeError(f"{n} upload(s) of kind 'custom' (parser definitions) exist; delete them on Upload data "
                           "first (status 'deleted' is kept), then run this migration again")

    # ---- watchlists: their snapshots, indicators and matches
    wl = "SELECT id FROM ti_feed_snapshot WHERE feed LIKE 'wl\\_%'"
    op.execute(f"DELETE FROM ti_match WHERE indicator_id IN (SELECT id FROM ti_indicator WHERE snapshot_id IN ({wl}))")
    op.execute("ALTER TABLE ti_indicator DISABLE TRIGGER trg_ti_indicator_guard")
    op.execute(f"DELETE FROM ti_indicator WHERE snapshot_id IN ({wl})")
    op.execute("ALTER TABLE ti_indicator ENABLE TRIGGER trg_ti_indicator_guard")
    op.execute("DELETE FROM ti_feed_snapshot WHERE feed LIKE 'wl\\_%'")

    # ---- parser builder
    op.execute(_guard_v5())
    op.drop_constraint(op.f("ck_ingest_batches_custom_has_definition"), "ingest_batches", type_="check")
    op.drop_constraint(op.f("fk_ingest_batches_parser_definition_id"), "ingest_batches", type_="foreignkey")
    op.drop_column("ingest_batches", "parser_definition_id")
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(KINDS_0022))
    op.drop_table("parser_activation")
    op.drop_table("parser_definition")


def downgrade() -> None:
    role = context.config.attributes["ipdr_app_role"]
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
        sa.CheckConstraint(f"target_table IN {TARGETS}", name=op.f("ck_parser_definition_target_table")),
        sa.CheckConstraint(f"format IN {FORMATS}", name=op.f("ck_parser_definition_format")),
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
        op.execute(f'GRANT SELECT, INSERT ON TABLE {table} TO "{role}"')
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(KINDS_0021))
    op.add_column("ingest_batches", sa.Column("parser_definition_id", sa.BigInteger))
    op.create_foreign_key(op.f("fk_ingest_batches_parser_definition_id"), "ingest_batches", "parser_definition",
                          ["parser_definition_id"], ["id"])
    op.create_check_constraint(op.f("ck_ingest_batches_custom_has_definition"), "ingest_batches",
                               "(data_kind = 'custom') = (parser_definition_id IS NOT NULL)")
    op.execute(_guard_v4())
