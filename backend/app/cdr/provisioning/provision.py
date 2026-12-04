"""Idempotent provisioning of the CDR schemas (safe to run at every container start).

    python -m app.cdr.provisioning

Everything lives in ONE database (common.main_database(), normally the case database casesdb), and the whole CDR module in ONE
schema, "cdr" (like IPDR's "ipdr"): D1's tables and read-only contract views, the audit store and the location tables. A database
made before that (schemas cdr_d1, cdr_contract, cdr_audit, cdr_d3) is moved into "cdr" by step 3a, without touching a row. Each
service's login finds its tables through a per-role search_path (set here), so the services' own SQL does not name the schema.

Uses ONLY psycopg (v3) with the superuser CDR_DB_ADMIN_USER; the Alembic runs happen in child processes
(the three vendored backends all call their package `app`) with the applications' own owner roles.

Order and reasons (details in docs/CDR_BACKEND.md):
  1 roles       reference-stack roles, passwords = HMAC(CDR_SECRET, "pw:<role>"), re-synced on every run
  2 database    the database must exist (docker compose creates it); CONNECT privileges for the CDR logins
  3a legacy     moves the objects of cdr_d1, cdr_contract, cdr_audit, cdr_d3 into "cdr" (ALTER ... SET SCHEMA: no row is copied or
                changed), renames the two migration-history tables, drops the then empty schemas. One transaction; nothing to do
                once done (and on a new database).
  3 d1          schema cdr (tables + the views), role search_path, alembic upgrade head (tables, triggers, cdr_contract
                views: source of truth), then the reader grants of backend/scripts/db/contract_reader_*.sql (idempotent)
  4 audit       schema cdr, cdr_alembic/audit/*.sql (the only SQL the search part needs in CDR_SOURCE=c01_view mode)
                + reader grant
  5 d3          postgis + btree_gist (public), schema cdr, role search_path, then alembic (location) upgrade head
  6 single      only when KH_DB_USER / KH_DB_PASSWORD are set (one login for the whole application): creates that login, with
                the rights the parts' own logins have and nothing more (no CREATE, no UPDATE/DELETE on evidence, custody or audit)
  d2            no objects of its own: its schema.sql / migrations/*.sql belong to the legacy_table mode and are
                NEVER applied (they would clash with D1's cdr_records, DATABASE_CONFLICTS DB-01).
No demo/test rows are inserted. Exit code 0 on success, non-zero on any failure.
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

from app.cdr.provisioning import common  # noqa: E402

import psycopg  # noqa: E402
from psycopg import sql  # noqa: E402


def status(step: str, message: str) -> None:
    print(f"[provision] {step:<9} {message}", flush=True)


class ProvisionError(RuntimeError):
    pass


# ----------------------------------------------------------------------------- connections
def admin_connect(dbname: str) -> psycopg.Connection:
    kwargs = dict(host=common.db_host(), port=common.db_port(), dbname=dbname,
                  user=common.require_env("CDR_DB_ADMIN_USER"), password=common.require_env("CDR_DB_ADMIN_PASSWORD"),
                  autocommit=True, connect_timeout=10, sslmode=common.sslmode())
    last: Exception | None = None
    # The database may still be starting when the container starts: retry (default up to ~60 s).
    for _ in range(max(1, int(os.environ.get("CDR_DB_WAIT_SECONDS", "60")) // 2)):
        try:
            return psycopg.connect(**kwargs)
        except psycopg.OperationalError as exc:
            last = exc
            if "does not exist" in str(exc) and dbname != "postgres":
                break
            time.sleep(2)
    raise ProvisionError(f"cannot connect to PostgreSQL {common.db_host()}:{common.db_port()}/{dbname} as "
                         f"{kwargs['user']}: {str(last).strip()}")


# ----------------------------------------------------------------------------- 1. roles
def step_roles(conn: psycopg.Connection) -> None:
    created = synced = 0
    # A managed server (Azure Database for PostgreSQL, ...) gives its admin login no real superuser rights: it may not name
    # SUPERUSER, REPLICATION or BYPASSRLS attributes at all. A new role gets NOSUPERUSER, NOREPLICATION and NOBYPASSRLS by
    # default, so the attributes are only spelled out when this login is a superuser (unchanged on a normal PostgreSQL server).
    is_super = bool(conn.execute("SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0])
    attrs = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS " if is_super else ""
    for role in (*common.GROUP_ROLES, *common.LOGIN_ROLES):
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        login = role in common.LOGIN_ROLES
        opts = sql.SQL(attrs) + sql.SQL("LOGIN" if login else "NOLOGIN")
        pw = sql.SQL(" PASSWORD {}").format(sql.Literal(common.role_password(role))) if login else sql.SQL("")
        verb = "ALTER" if exists else "CREATE"
        conn.execute(sql.SQL("{} ROLE {} WITH ").format(sql.SQL(verb), sql.Identifier(role)) + opts + pw)
        if exists:
            synced += 1
        else:
            created += 1
    for member in ("cdr_it_d2", "cdr_it_reader"):  # reference: GRANT cdr_contract_reader TO cdr_it_d2, cdr_it_reader
        conn.execute(sql.SQL("GRANT cdr_contract_reader TO {}").format(sql.Identifier(member)))
    status("roles", f"{created} created, {synced} synced (password); cdr_contract_reader -> cdr_it_d2, cdr_it_reader")


# ----------------------------------------------------------------------------- 2. databases
def ensure_database(conn: psycopg.Connection, name: str, connect_roles: list[str]) -> None:
    """The database is shared with the case application (and IPDR): it is NEVER created here, and PUBLIC's CONNECT
    privilege is left alone (revoking it would lock the other applications out). It only has to exist."""
    if not conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone():
        raise ProvisionError(f"database {name!r} does not exist: it is created by the database container "
                             f"(POSTGRES_DB); set CDR_DB_NAME to the right database")
    for role in connect_roles:
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(role)))


def ensure_schema(conn: psycopg.Connection, schema: str, owner: str | None) -> None:
    """Creates the schema (owned by `owner`, else by the admin login) and closes it to PUBLIC."""
    ident = sql.Identifier(schema)
    if owner:
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {} AUTHORIZATION {}").format(ident, sql.Identifier(owner)))
    else:
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(ident))
    conn.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(ident))


def set_search_path(conn: psycopg.Connection, roles: list[str], path: list[str]) -> None:
    """Per-database search_path of the logins: each service's SQL names no schema, so the path decides where its tables
    are. Takes effect for new connections of the role (the services connect after provisioning)."""
    value = sql.SQL(", ").join(sql.Identifier(p) for p in path)
    for role in roles:
        conn.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = {}").format(
            sql.Identifier(role), sql.Identifier(conn.info.dbname), value))


def step_databases(conn: psycopg.Connection) -> None:
    ensure_database(conn, common.db_name("d1"), ["cdr_it_migrator", "cdr_it_reader", "cdr_it_d2"])
    ensure_database(conn, common.db_name("audit"), ["cdr_it_audit_w", "cdr_it_audit_r"])
    ensure_database(conn, common.db_name("d3"), ["d3_owner", "d3_app"])
    names = sorted({common.db_name("d1"), common.db_name("audit"), common.db_name("d3")})
    status("database", ", ".join(names) + f" (schema {common.CDR_SCHEMA})")


# ----------------------------------------------------------------------------- child alembic runs
def migrate_child(which: str) -> int:
    """Runs inside the child process (its own environment: the settings of each migration chain are environment variables)."""
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    if which == "d1":
        # The import part's code is app.cdr, its migrations cdr_alembic/import.
        os.environ.update(common.d1_env())
        ini = common.BACKEND_DIR / "cdr_alembic" / "import" / "alembic.ini"
        cfg = Config(str(ini))
        cfg.set_main_option("script_location", str(ini.parent))
    elif which == "d3":
        os.environ["D3_MIGRATION_DATABASE_URL"] = common.pg_url("d3_owner", common.db_name("d3"), "postgresql+psycopg")
        os.environ["D3_TOWER_PROFILE"] = common.profile()["d3_tower_profile"]
        ini = common.BACKEND_DIR / "cdr_alembic" / "location" / "alembic.ini"
        cfg = Config(str(ini))
        cfg.set_main_option("script_location", str(ini.parent))
    else:
        raise SystemExit(f"unknown migrate target {which}")
    command.upgrade(cfg, "head")
    print("head=" + ScriptDirectory.from_config(cfg).get_current_head())
    return 0


def alembic_in_child(which: str) -> str:
    result = subprocess.run([sys.executable, "-m", "app.cdr.provisioning", "--migrate", which],
                            env={**os.environ}, cwd=str(common.BACKEND_DIR), capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-25:])
        raise ProvisionError(f"alembic upgrade for {which} failed (exit {result.returncode}):\n{tail}")
    return next((line[5:] for line in result.stdout.splitlines() if line.startswith("head=")), "?")


# ----------------------------------------------------------------------------- 3a. one schema for the CDR module
LEGACY_SCHEMAS = ("cdr_d1", "cdr_contract", "cdr_audit", "cdr_d3")  # the layout before: one schema per part
LEGACY_VERSION_TABLES = {"cdr_d1": "alembic_version_import", "cdr_d3": "alembic_version_location"}  # the two chains' histories


def _rewrite_schema_names(text: str, target: str) -> str:
    for old in LEGACY_SCHEMAS:
        text = text.replace(f"{old}.", f"{target}.")
    return text


def step_legacy_schemas(conn: psycopg.Connection) -> None:
    """Moves the CDR objects of an older database from cdr_d1 / cdr_contract / cdr_audit / cdr_d3 into the one CDR schema.

    Metadata only (ALTER ... SET SCHEMA): rows, indexes, constraints, triggers and privileges move with their table, so the
    data, the hash-linked custody chain and the append-only guards are exactly as they were. Functions whose text names an old
    schema are re-created with the new name (owner and privileges kept). All or nothing: one transaction."""
    target = common.CDR_SCHEMA
    present = [s for s in LEGACY_SCHEMAS if conn.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (s,)).fetchone()]
    if not present:
        return
    with conn.transaction():
        conn.execute(sql.SQL("CREATE SCHEMA IF NOT EXISTS {}").format(sql.Identifier(target)))
        # Each chain's migration-history table gets its own name first (both were "alembic_version" in their own schema).
        for schema, table in LEGACY_VERSION_TABLES.items():
            if schema in present and conn.execute("SELECT to_regclass(%s)", (f"{schema}.alembic_version",)).fetchone()[0]:
                conn.execute(sql.SQL("ALTER TABLE {}.alembic_version RENAME TO {}").format(sql.Identifier(schema), sql.Identifier(table)))
                conn.execute(sql.SQL("ALTER INDEX IF EXISTS {}.alembic_version_pkc RENAME TO {}").format(
                    sql.Identifier(schema), sql.Identifier(table + "_pkc")))
        moved = {"tables": 0, "views": 0, "sequences": 0, "functions": 0}
        for schema in present:
            # An owned sequence moves with its table: only the free ones are listed on their own.
            rels = conn.execute(
                "SELECT c.relname, c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = %s AND c.relkind IN ('r','p','v','m','S') AND NOT EXISTS ("
                "SELECT 1 FROM pg_depend d WHERE d.objid = c.oid AND d.classid = 'pg_class'::regclass "
                "AND d.deptype IN ('a','i') AND d.refobjid <> c.oid AND c.relkind = 'S')", (schema,)).fetchall()
            clash = [r for r, _ in rels if conn.execute("SELECT to_regclass(%s)", (f"{target}.{r}",)).fetchone()[0]]
            if clash:
                raise ProvisionError(f"cannot move {schema} into {target}: {target} already has {', '.join(sorted(clash))}")
            for name, kind in rels:
                noun = {"r": "TABLE", "p": "TABLE", "v": "VIEW", "m": "MATERIALIZED VIEW", "S": "SEQUENCE"}[kind]
                conn.execute(sql.SQL("ALTER {} {}.{} SET SCHEMA {}").format(
                    sql.SQL(noun), sql.Identifier(schema), sql.Identifier(name), sql.Identifier(target)))
                moved[{"r": "tables", "p": "tables", "v": "views", "m": "views", "S": "sequences"}[kind]] += 1
            funcs = conn.execute(
                "SELECT p.proname, pg_get_function_identity_arguments(p.oid) FROM pg_proc p "
                "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = %s", (schema,)).fetchall()
            for name, arguments in funcs:
                conn.execute(sql.SQL("ALTER FUNCTION {}.{}({}) SET SCHEMA {}").format(
                    sql.Identifier(schema), sql.Identifier(name), sql.SQL(arguments), sql.Identifier(target)))
                moved["functions"] += 1
        # A function body that names an old schema (e.g. a SECURITY DEFINER writer) is re-created with the new name.
        for oid, definition in conn.execute(
                "SELECT p.oid, pg_get_functiondef(p.oid) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                "WHERE n.nspname = %s AND p.prokind = 'f'", (target,)).fetchall():
            rewritten = _rewrite_schema_names(definition, target)
            if rewritten != definition:
                conn.execute(rewritten)
        for schema in present:
            left = conn.execute(
                "SELECT count(*) FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = %s",
                (schema,)).fetchone()[0]
            if left:
                raise ProvisionError(f"{schema} still holds {left} objects after the move; it is not dropped")
            conn.execute(sql.SQL("DROP SCHEMA {}").format(sql.Identifier(schema)))
    status("legacy", f"moved {', '.join(present)} into schema {target}: {moved['tables']} tables, {moved['views']} views, "
                     f"{moved['sequences']} sequences, {moved['functions']} functions (no row touched)")


def ensure_cdr_schema(conn: psycopg.Connection) -> None:
    """The one CDR schema: owned by the admin login, closed to PUBLIC; the migration logins may create in it, the others use it."""
    ensure_schema(conn, common.CDR_SCHEMA, None)
    ident = sql.Identifier(common.CDR_SCHEMA)
    conn.execute(sql.SQL("GRANT USAGE, CREATE ON SCHEMA {} TO cdr_it_migrator, d3_owner").format(ident))
    conn.execute(sql.SQL(
        "GRANT USAGE ON SCHEMA {} TO cdr_it_reader, cdr_it_d2, cdr_it_audit_w, cdr_it_audit_r, d3_app, cdr_contract_reader").format(ident))


# ----------------------------------------------------------------------------- 3. D1
def step_d1() -> None:
    with admin_connect(common.db_name("d1")) as conn:
        # Before the migrations: an older database's schemas are moved into the one CDR schema, which D1 creates its tables in
        # (the first schema of its login's search_path) and its view migration needs.
        step_legacy_schemas(conn)
        ensure_cdr_schema(conn)
        set_search_path(conn, ["cdr_it_migrator"], [common.schema("d1")])
    head = alembic_in_child("d1")
    with admin_connect(common.db_name("d1")) as conn:
        # Equivalent of scripts/db/contract_reader_role.sql + contract_reader_custody.sql (the migrations already grant
        # when the role exists; repeated idempotently, e.g. for a database migrated before the role existed).
        contract = common.CONTRACT_SCHEMA
        conn.execute(sql.SQL("REVOKE ALL ON SCHEMA {} FROM PUBLIC").format(sql.Identifier(contract)))
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO cdr_contract_reader").format(sql.Identifier(contract)))
        views = conn.execute("SELECT table_name FROM information_schema.views WHERE table_schema = %s", (contract,)).fetchall()
        for (view,) in views:
            ident = sql.SQL("{}.{}").format(sql.Identifier(contract), sql.Identifier(view))
            conn.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(ident))
            conn.execute(sql.SQL("GRANT SELECT ON {} TO cdr_contract_reader").format(ident))
        if len(views) < 3:
            raise ProvisionError(f"expected the 3 contract views (cdr_records_v1, source_files_v1, custody_events_v1), found {len(views)}")
    status("d1", f"alembic head {head}; cdr_contract_reader may SELECT {len(views)} contract views")


# ----------------------------------------------------------------------------- 4. audit
def step_audit() -> None:
    audit_dir = common.AUDIT_SQL_DIR
    files = sorted(audit_dir.glob("*.sql"))
    if not files:
        raise ProvisionError(f"no SQL files in {audit_dir}")
    schema = common.schema("audit")
    with admin_connect(common.db_name("audit")) as conn:
        ensure_schema(conn, schema, None)
        set_search_path(conn, ["cdr_it_audit_w", "cdr_it_audit_r"], [schema])
        # The files name no schema: they create their tables, functions and triggers in the first schema of the
        # search_path, which is the audit schema for this session too.
        conn.execute(sql.SQL("SET search_path = {}").format(sql.Identifier(schema)))
        for f in files:
            # The files are psql scripts using :"writer"; substitute the login D2 writes with.
            conn.execute(f.read_text(encoding="utf-8").replace(':"writer"', '"cdr_it_audit_w"'))
        # As in the reference dump: the reader login (used by D3) may only SELECT the audit events.
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO cdr_it_audit_w, cdr_it_audit_r").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("GRANT SELECT ON {}.audit_events TO cdr_it_audit_r").format(sql.Identifier(schema)))
        conn.execute(sql.SQL("GRANT SELECT ON {}.analysis_custody_events TO cdr_it_audit_r").format(sql.Identifier(schema)))
    status("audit", f"schema {schema}: applied {', '.join(f.name for f in files)}; writer cdr_it_audit_w, reader cdr_it_audit_r")


# ----------------------------------------------------------------------------- 5. D3
def step_d3() -> None:
    name = common.db_name("d3")
    with admin_connect(name) as conn:
        if not conn.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'postgis'").fetchone():
            raise ProvisionError(
                "PostGIS is not installed on this PostgreSQL server (extension 'postgis' is not available). D3 needs "
                "geography(Point,4326). Use a PostgreSQL image/package that includes PostGIS "
                "(e.g. Debian package postgresql-<major>-postgis-3, or an image such as pgvector + PostGIS).")
        conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")  # schema public, where D3's geography columns expect it
        # D3's migration 0004 says CREATE EXTENSION IF NOT EXISTS btree_gist: created here (the admin may), in public, so
        # the migration's owner login needs no CREATE privilege on the shared database. IPDR's GiST/trigram indexes use it too.
        conn.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")
        ensure_schema(conn, common.schema("d3"), "d3_owner")
        conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO d3_app").format(sql.Identifier(common.schema("d3"))))
        set_search_path(conn, ["d3_app", "d3_owner"], [common.schema("d3"), "public"])
        version = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'postgis'").fetchone()[0]
    head = alembic_in_child("d3")
    status("d3", f"postgis {version}; schema {common.schema('d3')}; alembic head {head}")


# ----------------------------------------------------------------------------- the evidence tables that are created on first use
def step_evidence_tables(conn: psycopg.Connection) -> None:
    """Creates evidence_blob, evidence_blob_chunk and evidence_withdrawal here, as their owner, if they do not exist yet.

    The import part creates them on first use (``CREATE TABLE IF NOT EXISTS``), which needs the owner login; a login that
    is only allowed to use the schema (the one login of the whole application) could not. Same statements, same owner."""
    from app.cdr.services import evidence_blob_mirror, evidence_withdrawal

    schema = common.schema("d1")
    conn.execute(sql.SQL("SET search_path = {}").format(sql.Identifier(schema)))
    conn.execute("SET ROLE cdr_it_migrator")
    try:
        for statement in (*evidence_blob_mirror._DDL, *evidence_withdrawal._DDL):  # noqa: SLF001
            conn.execute(statement)
    finally:
        conn.execute("RESET ROLE")


# ----------------------------------------------------------------------------- 6. one login for the whole application
D1_TABLES = ("case_access", "case_registry", "cdr_records", "custody_events", "duplicate_detections", "evidence_blob",
             "evidence_blob_chunk", "evidence_withdrawal", "import_batches", "record_identities", "source_files", "validation_errors")
# Roles whose rights the one login takes over (it becomes a member): the case application's runtime role, IPDR's runtime
# login, the location part's runtime login, the audit store's writer and reader, the read-only contract views.
ONE_LOGIN_MEMBER_OF = ("cm_runtime", "ipdr_app", "d3_app", "cdr_contract_reader", "cdr_it_audit_r", "cdr_it_audit_w")
IMPORT_BATCH_COLUMNS = ("status", "total_rows", "accepted_rows", "rejected_rows", "duplicate_rows", "started_at", "completed_at",
                        "notes", "source_timezone", "date_from", "date_to", "date_range_mode")
SOURCE_FILE_COLUMNS = ("status", "parse_options", "source_timezone", "total_rows", "accepted_rows", "rejected_rows", "duplicate_rows",
                       "duplicate_of_file_id", "error_code", "error_message", "processing_started_at", "processing_completed_at")


def step_single_login(conn: psycopg.Connection, user: str, password: str) -> None:
    """The one login of the whole application: not a superuser, no CREATE, owns nothing. It is a member of the roles above, so
    it can do exactly what the parts' own logins can, and on the import tables what the import part needs: SELECT and INSERT,
    UPDATE of the processing columns only. It cannot UPDATE or DELETE evidence, custody or audit rows, drop their triggers
    or create objects (the import part's own database security audit, app/cdr/security/db_audit.py, reports nothing)."""
    ident = sql.Identifier(user)
    attrs = "NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS " if conn.execute(
        "SELECT rolsuper FROM pg_roles WHERE rolname = current_user").fetchone()[0] else ""
    verb = "ALTER" if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (user,)).fetchone() else "CREATE"
    conn.execute(sql.SQL("{} ROLE {} WITH ").format(sql.SQL(verb), ident) + sql.SQL(attrs) + sql.SQL("LOGIN PASSWORD {}").format(sql.Literal(password)))
    conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(conn.info.dbname), ident))
    for role in ONE_LOGIN_MEMBER_OF:
        if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
            conn.execute(sql.SQL("GRANT {} TO {}").format(sql.Identifier(role), ident))
    schema = sql.Identifier(common.CDR_SCHEMA)
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA {} TO {}").format(schema, ident))
    for table in D1_TABLES:
        qualified = sql.SQL("{}.{}").format(schema, sql.Identifier(table))
        if conn.execute("SELECT to_regclass(%s)", (f"{common.CDR_SCHEMA}.{table}",)).fetchone()[0]:
            conn.execute(sql.SQL("GRANT SELECT, INSERT ON {} TO {}").format(qualified, ident))
    for table, columns in (("import_batches", IMPORT_BATCH_COLUMNS), ("source_files", SOURCE_FILE_COLUMNS)):
        conn.execute(sql.SQL("GRANT UPDATE ({}) ON {}.{} TO {}").format(
            sql.SQL(", ").join(sql.Identifier(c) for c in columns), schema, sql.Identifier(table), ident))
    status("single", f"login {user}: member of {', '.join(ONE_LOGIN_MEMBER_OF)}; SELECT+INSERT on the import tables, UPDATE of "
                     "their processing columns only; no CREATE")


# ----------------------------------------------------------------------------- main
def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--migrate", choices=("d1", "d3"), help=argparse.SUPPRESS)  # internal: child process
    args = parser.parse_args()
    if args.migrate:
        return migrate_child(args.migrate)
    try:
        common.require_env("CDR_SECRET")
        common.data_dir()
        with admin_connect("postgres") as conn:
            step_roles(conn)
            step_databases(conn)
        step_d1()
        step_audit()
        step_d3()
        with admin_connect(common.db_name("d1")) as conn:
            step_evidence_tables(conn)
            one_user, one_password = os.environ.get("KH_DB_USER", "").strip(), os.environ.get("KH_DB_PASSWORD", "")
            if one_user and one_password:
                step_single_login(conn, one_user, one_password)
        status("d2", "no database objects of its own in c01_view mode (reads D1 view, writes the audit store)")
    except (ProvisionError, psycopg.Error) as exc:
        print(f"[provision] FAILED: {exc}", file=sys.stderr, flush=True)
        return 1
    except SystemExit as exc:
        print(f"[provision] FAILED: {exc}", file=sys.stderr, flush=True)
        return 2
    status("done", "provisioning complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
