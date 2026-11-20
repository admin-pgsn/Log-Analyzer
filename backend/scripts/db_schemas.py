"""The IPDR schema inside the main database (one database, one schema per application).

    uv run python -m scripts.db_schemas

Runs with the owner login (POSTGRES_USER, a superuser), at every start of the Docker image, BEFORE the IPDR
migrations (the migrations run as the IPDR owner login, which may not create schemas or extensions). Idempotent. It:
1. installs the extensions IPDR's indexes use, pg_trgm and btree_gist, in the schema public (extensions are installed once
   per database; D3 of CDR Analysis uses btree_gist too);
2. creates the two IPDR logins if they do not exist yet (passwords from IPDR_DB_OWNER_PASSWORD / IPDR_DB_APP_PASSWORD);
3. creates the schema (IPDR_DB_SCHEMA, default "ipdr") owned by the IPDR owner login, closed to PUBLIC, with USAGE for the
   IPDR runtime login;
4. gives both IPDR logins the search_path "<schema>, public" in the database IPDR_DB_NAME. The IPDR code and migrations name
   no schema: their tables are created in, and found through, the first schema of that path.

IPDR_DB_NAME is the main database (casesdb) in the single-database deployment. Pointing it at a database of its own
works as well (the schema is then created there).
"""

import os
import re

from sqlalchemy import create_engine, text

from app.core.config import get_settings
from app.ipdr.config import ROLE_NAME_RE, get_settings as get_ipdr_settings

IDENTIFIER_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
# A database name may also contain hyphens (it is always double-quoted below), e.g. an Azure database "my-database".
DATABASE_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,62}$")


def quote(identifier: str, what: str, pattern: re.Pattern[str] = IDENTIFIER_RE) -> str:
    """Identifiers come from the environment: accept plain lower-case names only, then quote them."""
    if not pattern.fullmatch(identifier):
        raise SystemExit(f"{what} {identifier!r} must match {pattern.pattern}")
    return f'"{identifier}"'


def main() -> None:
    main_settings, ipdr = get_settings(), get_ipdr_settings()
    schema = os.environ.get("IPDR_DB_SCHEMA", "ipdr").strip() or "ipdr"
    owner, app = ipdr.DB_OWNER_USER, ipdr.DB_APP_USER
    for role in (owner, app):
        if not ROLE_NAME_RE.fullmatch(role):
            raise SystemExit(f"invalid IPDR role name {role!r}")
    q_schema, q_owner, q_app, q_db = quote(schema, "IPDR_DB_SCHEMA"), quote(owner, "role"), quote(app, "role"), quote(ipdr.DB_NAME, "database", DATABASE_RE)

    # The main database's superuser login, connected to the database IPDR lives in.
    url = main_settings.database_url.set(database=ipdr.DB_NAME)
    engine = create_engine(url, isolation_level="AUTOCOMMIT")
    with engine.connect() as connection:
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
        connection.execute(text("CREATE EXTENSION IF NOT EXISTS btree_gist"))
        for role, password in ((owner, ipdr.DB_OWNER_PASSWORD), (app, ipdr.DB_APP_PASSWORD)):
            exists = connection.execute(text("SELECT 1 FROM pg_roles WHERE rolname = :r"), {"r": role}).scalar()
            if exists:
                continue
            if password is None:
                raise SystemExit(f"IPDR role {role} does not exist and its password is not set (IPDR_DB_OWNER_PASSWORD)")
            # CREATE ROLE takes no bind parameter for the password: let the server build the statement from a setting.
            connection.execute(text("SELECT set_config('kh.ipdr_role', :r, false), set_config('kh.ipdr_pw', :p, false)"),
                               {"r": role, "p": password.get_secret_value()})
            connection.execute(text("""DO $$ BEGIN
                EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD %L',
                               current_setting('kh.ipdr_role'), current_setting('kh.ipdr_pw'));
            END $$"""))
            print(f"IPDR login {role} created")
        connection.execute(text(f"CREATE SCHEMA IF NOT EXISTS {q_schema} AUTHORIZATION {q_owner}"))
        connection.execute(text(f"REVOKE ALL ON SCHEMA {q_schema} FROM PUBLIC"))
        connection.execute(text(f"GRANT USAGE ON SCHEMA {q_schema} TO {q_app}"))
        connection.execute(text(f"GRANT CONNECT ON DATABASE {q_db} TO {q_owner}, {q_app}"))
        for role in (q_owner, q_app):
            connection.execute(text(f"ALTER ROLE {role} IN DATABASE {q_db} SET search_path = {q_schema}, public"))
    engine.dispose()
    print(f"IPDR schema '{schema}' is ready in database '{ipdr.DB_NAME}' (logins {owner} / {app}: search_path {schema}, public)")


if __name__ == "__main__":
    main()
