-- Read-only consumer role for the c01.v1 contract view (S5-A, integration OPEN-01/OPEN-13).
--
-- RUN AS A DBA (superuser or a role with CREATEROLE), ONCE per database, AFTER
-- `alembic upgrade head` has created cdr_contract.cdr_records_v1 (revision c3a91f5d7e20)
-- and AFTER backend/scripts/db/secure_roles.sql:
--
--   psql -v ON_ERROR_STOP=1 -d <database> -f backend/scripts/db/contract_reader_role.sql
--
-- Result:
--   cdr_contract_reader  NOLOGIN  USAGE on schema cdr_contract, SELECT on
--                                 cdr_contract.cdr_records_v1 ONLY. Nothing on public.*.
--
-- Consumer logins (Developer 2 / Developer 3) are NOT created here. When approved, a DBA
-- creates them separately and sets the password interactively, never in a file:
--
--   CREATE ROLE cdr_d2_reader LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
--   GRANT cdr_contract_reader TO cdr_d2_reader;
--   \password cdr_d2_reader
--
-- (Role names cdr_d2_reader / cdr_d3_reader are PROPOSED, DATABASE_CONFLICTS DB-11.)
-- Idempotent: safe to re-run.

\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_contract_reader') THEN
        CREATE ROLE cdr_contract_reader NOLOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION;
    END IF;
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_owner') THEN
        -- Same owner as the base tables (secure_roles.sql); the view runs with its rights.
        ALTER SCHEMA cdr_contract OWNER TO cdr_owner;
        ALTER VIEW cdr_contract.cdr_records_v1 OWNER TO cdr_owner;
    END IF;
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO cdr_contract_reader', current_database());
END
$$;

REVOKE ALL ON SCHEMA cdr_contract FROM PUBLIC;
REVOKE ALL ON cdr_contract.cdr_records_v1 FROM PUBLIC;
REVOKE ALL ON cdr_contract.cdr_records_v1 FROM cdr_contract_reader;

GRANT USAGE ON SCHEMA cdr_contract TO cdr_contract_reader;
GRANT SELECT ON cdr_contract.cdr_records_v1 TO cdr_contract_reader;

-- The application role does not need the contract view.
DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_app') THEN
        REVOKE ALL ON SCHEMA cdr_contract FROM cdr_app;
        REVOKE ALL ON cdr_contract.cdr_records_v1 FROM cdr_app;
    END IF;
END
$$;

COMMIT;
