"""Idempotent provisioning of the CDR databases (safe to run at every container start).

    python backend/cdr/runner/provision.py

Uses ONLY psycopg (v3) with the superuser CDR_DB_ADMIN_USER; the Alembic runs happen in child processes
(the three vendored backends all call their package `app`) with the applications' own owner roles.

Order and reasons (details in backend/cdr/README.md):
  1 roles       reference-stack roles, passwords = HMAC(CDR_SECRET, "pw:<role>"), re-synced on every run
  2 databases   cdr_d1 (owner cdr_it_migrator), cdr_audit, cdr_d3 (PostGIS) + CONNECT privileges
  3 d1          alembic upgrade head (creates tables, triggers, cdr_contract views: source of truth), then the
                reader grants of backend/scripts/db/contract_reader_*.sql (re-applied, idempotent)
  4 audit       d2/database/shared_audit/*.sql (the only SQL D2 needs in CDR_SOURCE=c01_view mode) + reader grant
  5 d3          postgis, schema cdr_d3, role search_path (what infra/postgres/init did), then alembic (cdr_d3) upgrade head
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
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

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
    for role in (*common.GROUP_ROLES, *common.LOGIN_ROLES):
        exists = conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone()
        login = role in common.LOGIN_ROLES
        opts = sql.SQL("NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS ") + sql.SQL("LOGIN" if login else "NOLOGIN")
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
def ensure_database(conn: psycopg.Connection, name: str, owner: str | None, connect_roles: list[str]) -> bool:
    exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,)).fetchone()
    if not exists:
        stmt = sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name))
        if owner:
            stmt += sql.SQL(" OWNER {}").format(sql.Identifier(owner))
        conn.execute(stmt)
    conn.execute(sql.SQL("REVOKE ALL ON DATABASE {} FROM PUBLIC").format(sql.Identifier(name)))
    for role in connect_roles:
        conn.execute(sql.SQL("GRANT CONNECT ON DATABASE {} TO {}").format(sql.Identifier(name), sql.Identifier(role)))
    return not exists


def step_databases(conn: psycopg.Connection) -> None:
    d1 = ensure_database(conn, common.db_name("d1"), "cdr_it_migrator", ["cdr_contract_reader"])
    au = ensure_database(conn, common.db_name("audit"), None, ["cdr_it_audit_w", "cdr_it_audit_r"])
    d3 = ensure_database(conn, common.db_name("d3"), None, ["d3_owner", "d3_app"])
    # d3_owner may create trusted extensions (migration 0004 creates btree_gist in schema cdr_d3).
    conn.execute(sql.SQL("GRANT CREATE ON DATABASE {} TO d3_owner").format(sql.Identifier(common.db_name("d3"))))
    names = ((common.db_name("d1"), d1), (common.db_name("audit"), au), (common.db_name("d3"), d3))
    status("databases", ", ".join(f"{n} ({'created' if c else 'exists'})" for n, c in names))


# ----------------------------------------------------------------------------- child alembic runs
def migrate_child(which: str) -> int:
    """Runs inside the child process: one `app` package per process."""
    from alembic import command
    from alembic.config import Config
    from alembic.script import ScriptDirectory

    if which == "d1":
        os.environ.update(common.d1_env())
        common.prepare_child(common.D1_DIR)
        cfg = Config(str(common.D1_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(common.D1_DIR / "migrations"))
    elif which == "d3":
        os.environ["D3_MIGRATION_DATABASE_URL"] = common.pg_url("d3_owner", common.db_name("d3"), "postgresql+psycopg")
        os.environ["D3_TOWER_PROFILE"] = common.profile()["d3_tower_profile"]
        common.prepare_child(common.D3_DIR)
        cfg = Config(str(common.D3_DIR / "alembic.ini"))
        cfg.set_main_option("script_location", str(common.D3_DIR / "migrations" / "cdr_d3"))
    else:
        raise SystemExit(f"unknown migrate target {which}")
    command.upgrade(cfg, "head")
    print("head=" + ScriptDirectory.from_config(cfg).get_current_head())
    return 0


def alembic_in_child(which: str) -> str:
    result = subprocess.run([sys.executable, str(Path(__file__).resolve()), "--migrate", which],
                            env={**os.environ}, capture_output=True, text=True, timeout=600)
    if result.returncode != 0:
        tail = "\n".join((result.stdout + result.stderr).strip().splitlines()[-25:])
        raise ProvisionError(f"alembic upgrade for {which} failed (exit {result.returncode}):\n{tail}")
    return next((line[5:] for line in result.stdout.splitlines() if line.startswith("head=")), "?")


# ----------------------------------------------------------------------------- 3. D1
def step_d1() -> None:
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
    audit_dir = common.D2_DIR / "database" / "shared_audit"
    files = sorted(audit_dir.glob("*.sql"))
    if not files:
        raise ProvisionError(f"no SQL files in {audit_dir}")
    with admin_connect(common.db_name("audit")) as conn:
        for f in files:
            # The files are psql scripts using :"writer"; substitute the login D2 writes with.
            conn.execute(f.read_text(encoding="utf-8").replace(':"writer"', '"cdr_it_audit_w"'))
        # As in the reference dump: the reader login (used by D3) may only SELECT the audit events.
        conn.execute("GRANT USAGE ON SCHEMA public TO cdr_it_audit_w, cdr_it_audit_r")
        conn.execute("GRANT SELECT ON audit_events TO cdr_it_audit_r")
    status("audit", f"applied {', '.join(f.name for f in files)}; writer cdr_it_audit_w, reader cdr_it_audit_r")


# ----------------------------------------------------------------------------- 5. D3
def step_d3() -> None:
    name = common.db_name("d3")
    with admin_connect(name) as conn:
        if not conn.execute("SELECT 1 FROM pg_available_extensions WHERE name = 'postgis'").fetchone():
            raise ProvisionError(
                "PostGIS is not installed on this PostgreSQL server (extension 'postgis' is not available). D3 needs "
                "geography(Point,4326). Use a PostgreSQL image/package that includes PostGIS "
                "(e.g. Debian package postgresql-<major>-postgis-3, or an image such as pgvector + PostGIS).")
        conn.execute("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        conn.execute("CREATE EXTENSION IF NOT EXISTS postgis")  # schema public, where D3's geography columns expect it
        conn.execute("CREATE SCHEMA IF NOT EXISTS cdr_d3 AUTHORIZATION d3_owner")
        conn.execute("REVOKE ALL ON SCHEMA cdr_d3 FROM PUBLIC")
        conn.execute("GRANT USAGE ON SCHEMA cdr_d3 TO d3_app")
        for role in ("d3_app", "d3_owner"):
            conn.execute(sql.SQL("ALTER ROLE {} IN DATABASE {} SET search_path = cdr_d3, public")
                         .format(sql.Identifier(role), sql.Identifier(name)))
        version = conn.execute("SELECT extversion FROM pg_extension WHERE extname = 'postgis'").fetchone()[0]
    head = alembic_in_child("d3")
    status("d3", f"postgis {version}; schema cdr_d3; alembic head {head}")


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
