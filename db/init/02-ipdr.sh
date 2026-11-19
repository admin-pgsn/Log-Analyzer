#!/bin/bash
# Prepare IPDR Analysis inside the main database: its two logins and its own schema.
# Runs once on the first start of the PostgreSQL container (docker-entrypoint-initdb.d).
# Variables are injected by docker-compose.yml via the postgres container's environment.
#
# One database, one schema per application: IPDR's tables live in the schema "ipdr" of $POSTGRES_DB (casesdb), next to the
# case application (public) and CDR Analysis (cdr_d1, cdr_audit, cdr_d3). The backend repeats these steps at every start
# (backend/scripts/db_schemas.py), so this script only matters for a database you use without the backend container.
set -e

IPDR_OWNER="${IPDR_DB_OWNER_USER:-ipdr_owner}"
IPDR_OWNER_PASS="${IPDR_DB_OWNER_PASSWORD:-ipdr_owner_pass}"
IPDR_APP="${IPDR_DB_APP_USER:-ipdr_app}"
IPDR_APP_PASS="${IPDR_DB_APP_PASSWORD:-ipdr_app_pass}"
IPDR_SCHEMA="${IPDR_DB_SCHEMA:-ipdr}"

psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<-EOSQL
  -- Schema-owner role: used only by Alembic migrations (DDL).
  DO \$\$
  BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$IPDR_OWNER') THEN
      CREATE ROLE $IPDR_OWNER LOGIN PASSWORD '$IPDR_OWNER_PASS';
    END IF;
  END \$\$;

  -- Runtime app role: least-privilege data access (SELECT / INSERT / UPDATE / DELETE only).
  DO \$\$
  BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '$IPDR_APP') THEN
      CREATE ROLE $IPDR_APP LOGIN PASSWORD '$IPDR_APP_PASS';
    END IF;
  END \$\$;

  -- Extensions IPDR's indexes use. Installed once per database, in public.
  CREATE EXTENSION IF NOT EXISTS pg_trgm;
  CREATE EXTENSION IF NOT EXISTS btree_gist;

  -- IPDR's schema, owned by the schema-owner role so it can create the tables in it.
  CREATE SCHEMA IF NOT EXISTS $IPDR_SCHEMA AUTHORIZATION $IPDR_OWNER;
  REVOKE ALL ON SCHEMA $IPDR_SCHEMA FROM PUBLIC;
  GRANT USAGE ON SCHEMA $IPDR_SCHEMA TO $IPDR_APP;

  -- IPDR's code names no schema: both its logins look in "$IPDR_SCHEMA" first (public holds the extensions).
  ALTER ROLE $IPDR_OWNER IN DATABASE $POSTGRES_DB SET search_path = $IPDR_SCHEMA, public;
  ALTER ROLE $IPDR_APP   IN DATABASE $POSTGRES_DB SET search_path = $IPDR_SCHEMA, public;
  -- (Alembic grants table privileges to the app role after each migration.)
EOSQL

echo "IPDR schema '$IPDR_SCHEMA' in database '$POSTGRES_DB' and roles '$IPDR_OWNER' / '$IPDR_APP' are ready."
