"""One schema ("cdr") for the whole CDR module: retire the unused first CDR tables of migrations 0027 / 0028.

Revision ID: 0029
Revises: 0028
Create Date: 2026-12-03

Migrations 0027 and 0028 created a first, never used CDR design in the schema `cdr` (import_batches, records, custody_events,
validation_errors, all empty: the CDR import part that is part of the application has its own tables). The CDR module now lives
in `cdr` as a whole (import, contract views, audit store, location: see app/cdr/provisioning/provision.py), and three of those
table names clash with the names of the real CDR tables. So:

1. The four old tables are dropped, but only when they are really the old ones (their append-only / status-only triggers are
   there) and only when they hold no row: a table that has rows stops the migration, and a table of the same name that is
   not the old one (the real CDR table, in a database where the CDR schemas are already merged) is never touched.
2. ``cm_grant_runtime()`` goes back to covering the schema `public` only. Its block for `cdr` would grant the case
   application's runtime role INSERT and UPDATE on every table that schema now holds, the evidence tables of CDR among them.
3. The case application's runtime role keeps no access to the schema `cdr` (the CDR parts' own roles have it).

Downgrade restores the function of 0028 and re-creates nothing else: the old tables were empty and unused.
"""
from alembic import op
import sqlalchemy as sa

revision = "0029"
down_revision = "0028"
branch_labels = None
depends_on = None

# table -> the trigger that only the old table has
OLD_TABLES = {
    "import_batches": "cdr_import_batches_status_only",
    "records": "cdr_forbid_change_records",
    "custody_events": "cdr_forbid_change_custody_events",
}
OLD_FUNCTIONS = ("cdr_import_batches_status_only", "cdr_forbid_change_records", "cdr_forbid_change_custody_events")

PUBLIC_ONLY = """
CREATE OR REPLACE FUNCTION cm_grant_runtime() RETURNS void LANGUAGE plpgsql AS $$
DECLARE
    t record;
    deletable text[] := ARRAY[
        'document_pages', 'document_chunks', 'document_provisions',
        'case_events', 'case_entities', 'uploads', 'upload_chunks',
        'case_access_grants', 'audit_events', 'user_mfa'
    ];
BEGIN
    GRANT USAGE ON SCHEMA public TO cm_runtime;
    GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO cm_runtime;
    FOR t IN SELECT c.oid, c.relname
             FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
             WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') LOOP
        EXECUTE format('REVOKE ALL ON TABLE %I FROM cm_runtime', t.relname);
        IF t.relname = 'alembic_version' THEN
            EXECUTE format('GRANT SELECT ON TABLE %I TO cm_runtime', t.relname);
        ELSIF EXISTS (
            SELECT 1 FROM pg_trigger g
            WHERE g.tgrelid = t.oid
              AND g.tgname = 'cm_' || t.relname || '_permanent'
              AND t.relname <> 'audit_events'
        ) THEN
            EXECUTE format('GRANT SELECT, INSERT ON TABLE %I TO cm_runtime', t.relname);
        ELSIF t.relname = ANY (deletable) THEN
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I TO cm_runtime', t.relname);
        ELSE
            EXECUTE format('GRANT SELECT, INSERT, UPDATE ON TABLE %I TO cm_runtime', t.relname);
        END IF;
    END LOOP;
END $$
"""


def _is_old_table(conn, table: str, trigger: str) -> bool:
    return bool(conn.execute(sa.text(
        "SELECT EXISTS (SELECT 1 FROM pg_trigger g JOIN pg_class c ON c.oid = g.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
        "WHERE n.nspname = 'cdr' AND c.relname = :t AND g.tgname = :g)"), {"t": table, "g": trigger}).scalar())


def upgrade() -> None:
    conn = op.get_bind()
    # The old validation_errors table has no trigger of its own that tells it from the real one: it is the old one when the
    # old import_batches (its parent) is, and it is dropped before its parent.
    old_parent = _is_old_table(conn, "import_batches", OLD_TABLES["import_batches"])
    to_drop = []
    if old_parent and conn.execute(sa.text("SELECT to_regclass('cdr.validation_errors')")).scalar():
        to_drop.append("validation_errors")
    to_drop += [t for t, trg in OLD_TABLES.items() if t != "import_batches" and _is_old_table(conn, t, trg)]
    if old_parent:
        to_drop.append("import_batches")
    for table in to_drop:
        rows = conn.execute(sa.text(f'SELECT count(*) FROM cdr."{table}"')).scalar()
        if rows:
            raise RuntimeError(f"cdr.{table} holds {rows} rows: it is not the empty, unused table this migration retires; "
                               "nothing was changed")
    for table in to_drop:
        op.execute(f'DROP TABLE cdr."{table}"')
    if to_drop:
        for function in OLD_FUNCTIONS:
            op.execute(f"DROP FUNCTION IF EXISTS public.{function}()")
    op.execute(PUBLIC_ONLY)
    op.execute("REVOKE ALL ON SCHEMA cdr FROM cm_runtime")


def downgrade() -> None:
    # What 0028 had: the function that also grants on `cdr` (the retired tables are not re-created: they were empty, unused).
    op.execute("""
        CREATE OR REPLACE FUNCTION cm_grant_runtime() RETURNS void LANGUAGE plpgsql AS $$
        DECLARE
            t record;
            deletable text[] := ARRAY[
                'document_pages', 'document_chunks', 'document_provisions',
                'case_events', 'case_entities', 'uploads', 'upload_chunks',
                'case_access_grants', 'audit_events', 'user_mfa'
            ];
        BEGIN
            GRANT USAGE ON SCHEMA public TO cm_runtime;
            GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO cm_runtime;
            FOR t IN SELECT c.oid, c.relname
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') LOOP
                EXECUTE format('REVOKE ALL ON TABLE %I FROM cm_runtime', t.relname);
                IF t.relname = 'alembic_version' THEN
                    EXECUTE format('GRANT SELECT ON TABLE %I TO cm_runtime', t.relname);
                ELSIF EXISTS (
                    SELECT 1 FROM pg_trigger g
                    WHERE g.tgrelid = t.oid
                      AND g.tgname = 'cm_' || t.relname || '_permanent'
                      AND t.relname <> 'audit_events'
                ) THEN
                    EXECUTE format('GRANT SELECT, INSERT ON TABLE %I TO cm_runtime', t.relname);
                ELSIF t.relname = ANY (deletable) THEN
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I TO cm_runtime', t.relname);
                ELSE
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON TABLE %I TO cm_runtime', t.relname);
                END IF;
            END LOOP;

            -- cdr schema (as in 0028)
            GRANT USAGE ON SCHEMA cdr TO cm_runtime;
            FOR t IN SELECT c.oid, c.relname
                     FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                     WHERE n.nspname = 'cdr' AND c.relkind IN ('r', 'p') LOOP
                EXECUTE format('REVOKE ALL ON cdr.%I FROM cm_runtime', t.relname);
                IF EXISTS (
                    SELECT 1 FROM pg_trigger g
                    WHERE g.tgrelid = t.oid
                      AND g.tgname LIKE 'cdr_forbid_change_%'
                ) THEN
                    EXECUTE format('GRANT SELECT, INSERT ON cdr.%I TO cm_runtime', t.relname);
                ELSE
                    EXECUTE format('GRANT SELECT, INSERT, UPDATE ON cdr.%I TO cm_runtime', t.relname);
                END IF;
            END LOOP;
        END $$
    """)
