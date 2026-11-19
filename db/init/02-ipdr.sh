#!/bin/bash
# Create the IPDR database, schema-owner role, and runtime app role.
# Runs once on the first start of the PostgreSQL container (docker-entrypoint-initdb.d).
# Variables are injected by docker-compose.yml via the postgres container's environment.
set -e

IPDR_OWNER="${IPDR_DB_OWNER_USER:-ipdr_owner}"
IPDR_OWNER_PASS="${IPDR_DB_OWNER_PASSWORD:-ipdr_owner_pass}"
IPDR_APP="${IPDR_DB_APP_USER:-ipdr_app}"
IPDR_APP_PASS="${IPDR_DB_APP_PASSWORD:-ipdr_app_pass}"
IPDR_DB="${IPDR_DB_NAME:-ipdr}"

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

  -- IPDR database owned by ipdr_owner so it can create the schema.
  SELECT 'CREATE DATABASE $IPDR_DB OWNER $IPDR_OWNER'
  WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname = '$IPDR_DB')\gexec

  -- Allow the app role to connect (Alembic grants table privileges after migration).
  GRANT CONNECT ON DATABASE $IPDR_DB TO $IPDR_APP;
EOSQL

echo "IPDR database '$IPDR_DB' and roles '$IPDR_OWNER' / '$IPDR_APP' are ready."
