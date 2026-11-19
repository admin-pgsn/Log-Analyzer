"""Exports can be deleted with a reason (owner request 2026-11-12, section E20).

* ``exports.deleted_at``, ``deleted_by``, ``delete_reason`` (all set together, CHECK ``deleted_has_details``). The
  record stays as a tombstone (who, when, why, and every hash of the package); the package files are removed by the
  application after the commit; the audit ledger records ``export.delete``.
* The append-only trigger becomes ``ipdr_exports_guard``: the only allowed UPDATE sets the three delete columns on a
  record that is not deleted yet and leaves every other column unchanged. Everything else stays refused
  ("export records are append-only"). DELETE of rows stays impossible (no grant, unchanged).
* ``ipdr_delete_export(export, deleted_by, reason)`` (SECURITY DEFINER, search_path pinned; EXECUTE for the app role
  only): the app role still has no UPDATE grant on ``exports``.

Downgrade refuses while deleted exports exist.

Revision ID: 0024_export_delete
Revises: 0023_case_report
Create Date: 2026-11-12
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0024_export_delete"
down_revision = "0023_case_report"
branch_labels = None
depends_on = None


def _in_schema(sql_text: str) -> str:
    """These functions name their schema (a pinned search_path, public.%I). When the IPDR tables are in a schema of a
    shared database (the single-database deployment: schema ipdr) and not in public, name that schema instead.
    current_schema() is the first schema of the owner login's search_path, where this migration creates its tables."""
    if op.get_context().as_sql:  # offline SQL generation has no connection to ask
        return sql_text
    schema = op.get_bind().exec_driver_sql("SELECT current_schema()").scalar()
    if schema == "public":
        return sql_text
    return sql_text.replace("search_path = public, pg_temp", f"search_path = {schema}, public, pg_temp").replace("public.", f"{schema}.")

GUARD = """
CREATE FUNCTION ipdr_exports_guard() RETURNS trigger
LANGUAGE plpgsql SET search_path = public, pg_temp AS $$
BEGIN
    IF OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL
       AND (to_jsonb(NEW) - 'deleted_at' - 'deleted_by' - 'delete_reason')
         = (to_jsonb(OLD) - 'deleted_at' - 'deleted_by' - 'delete_reason') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'export records are append-only (only a deletion with a reason is allowed)'
        USING ERRCODE = 'restrict_violation';
END $$"""

DELETE_FUNCTION = """
CREATE FUNCTION ipdr_delete_export(p_export uuid, p_by text, p_reason text) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
BEGIN
    IF p_by IS NULL OR btrim(p_by) = '' OR p_reason IS NULL OR length(btrim(p_reason)) < 5 THEN
        RAISE EXCEPTION 'deleting an export needs the user and a reason of at least 5 characters'
            USING ERRCODE = 'check_violation';
    END IF;
    UPDATE exports SET deleted_at = clock_timestamp(), deleted_by = left(p_by, 64), delete_reason = left(btrim(p_reason), 500)
     WHERE id = p_export AND deleted_at IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'export % does not exist or is already deleted', p_export USING ERRCODE = 'no_data_found';
    END IF;
END $$"""


def upgrade() -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.add_column("exports", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.add_column("exports", sa.Column("deleted_by", sa.String(64)))
    op.add_column("exports", sa.Column("delete_reason", sa.Text))
    op.create_check_constraint(op.f("ck_exports_deleted_has_details"), "exports",
                               "(deleted_at IS NULL) = (deleted_by IS NULL) AND (deleted_at IS NULL) = (delete_reason IS NULL)")
    op.execute("DROP TRIGGER trg_exports_append_only ON exports")
    op.execute(_in_schema(GUARD))
    op.execute("CREATE TRIGGER trg_exports_append_only BEFORE UPDATE ON exports FOR EACH ROW "
               "EXECUTE FUNCTION ipdr_exports_guard()")
    op.execute(_in_schema(DELETE_FUNCTION))
    op.execute("REVOKE ALL ON FUNCTION ipdr_delete_export(uuid, text, text) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION ipdr_delete_export(uuid, text, text) TO "{role}"')


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM exports WHERE deleted_at IS NOT NULL")).scalar()
    if n:
        raise RuntimeError(f"{n} deleted export(s) exist; their tombstones cannot be removed, downgrade refused")
    op.execute("DROP FUNCTION ipdr_delete_export(uuid, text, text)")
    op.execute("DROP TRIGGER trg_exports_append_only ON exports")
    op.execute("DROP FUNCTION ipdr_exports_guard()")
    op.execute("CREATE TRIGGER trg_exports_append_only BEFORE UPDATE ON exports FOR EACH ROW "
               "EXECUTE FUNCTION ipdr_reject_modification('export records are append-only')")
    op.drop_constraint(op.f("ck_exports_deleted_has_details"), "exports", type_="check")
    op.drop_column("exports", "delete_reason")
    op.drop_column("exports", "deleted_by")
    op.drop_column("exports", "deleted_at")
