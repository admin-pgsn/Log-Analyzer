"""Idempotent provisioning of the CDR schemas (safe to run at every container start).

    python -m app.cdr.provisioning

Everything lives in ONE database (common.main_database(), normally the case database casesdb), one schema per service:
cdr_d1 (+ cdr_contract, D1's views), cdr_audit, cdr_d3. Each service's login finds its tables through a per-role
search_path (set here), so the services' own SQL does not name the schema.

Uses ONLY psycopg (v3) with the superuser CDR_DB_ADMIN_USER; the Alembic runs happen in child processes
(the three vendored backends all call their package `app`) with the applications' own owner roles.

Order and reasons (details in docs/CDR_BACKEND.md):
  1 roles       reference-stack roles, passwords = HMAC(CDR_SECRET, "pw:<role>"), re-synced on every run
  2 database    the database must exist (docker compose creates it); CONNECT privileges for the CDR logins
  3 d1          schemas cdr_d1 + cdr_contract, role search_path, alembic upgrade head (tables, triggers, cdr_contract
                views: source of truth), then the reader grants of backend/scripts/db/contract_reader_*.sql (idempotent)
  4 audit       schema cdr_audit, cdr_alembic/audit/*.sql (the only SQL the search part needs in CDR_SOURCE=c01_view mode)
                + reader grant
  5 d3          postgis + btree_gist (public), schema cdr_d3, role search_path, then alembic (cdr_d3) upgrade head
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
    status("database", ", ".join(names) + f" (schemas {common.schema('d1')}, {common.CONTRACT_SCHEMA}, "
                                          f"{common.schema('audit')}, {common.schema('d3')})")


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


# ----------------------------------------------------------------------------- 3. D1
def step_d1() -> None:
    with admin_connect(common.db_name("d1")) as conn:
        # Before the migrations: D1 creates its tables in the first schema of its login's search_path, and its view
        # migration needs the (already existing) cdr_contract schema. cdr_it_migrator owns both, as it owned the old database.
        ensure_schema(conn, common.schema("d1"), "cdr_it_migrator")
        ensure_schema(conn, common.CONTRACT_SCHEMA, "cdr_it_migrator")
        set_search_path(conn, ["cdr_it_migrator"], [common.schema("d1")])
    head = alembic_in_child("d1")
    with admin_connect(common.db_name("d1")) as conn:
        # Equivalent of scripts/db/contract_reader_role.sql + contract_reader_custody.sql (the migrations already grant
        # when the role exists; repeated idempotently, e.g. for a database migrated before the role existed).
        conn.execute("REVOKE ALL ON SCHEMA cdr_contract FROM PUBLIC")
        conn.execute("GRANT USAGE ON SCHEMA cdr_contract TO cdr_contract_reader")
        views = conn.execute("SELECT table_name FROM information_schema.views WHERE table_schema = 'cdr_contract'").fetchall()
        for (view,) in views:
            ident = sql.SQL("cdr_contract.{}").format(sql.Identifier(view))
            conn.execute(sql.SQL("REVOKE ALL ON {} FROM PUBLIC").format(ident))
            conn.execute(sql.SQL("GRANT SELECT ON {} TO cdr_contract_reader").format(ident))
        if len(views) < 3:
            raise ProvisionError(f"expected the 3 cdr_contract views (cdr_records_v1, source_files_v1, custody_events_v1), found {len(views)}")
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
