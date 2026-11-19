-- Read access of the contract reader role to the c04.v1 / c06.v1 views (C-06).
--
-- RUN AS A DBA, ONCE per database, AFTER `alembic upgrade head` created
-- cdr_contract.source_files_v1 and cdr_contract.custody_events_v1 (revision d5f2a7c9b310)
-- and AFTER backend/scripts/db/contract_reader_role.sql:
--
--   psql -v ON_ERROR_STOP=1 -d <database> -f backend/scripts/db/contract_reader_custody.sql
--
-- Result: cdr_contract_reader may SELECT the two views. Nothing on public.*.
-- Idempotent. No password or login role is created here.

\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_owner') THEN
        ALTER VIEW cdr_contract.source_files_v1 OWNER TO cdr_owner;
        ALTER VIEW cdr_contract.custody_events_v1 OWNER TO cdr_owner;
    END IF;
END
$$;

REVOKE ALL ON cdr_contract.source_files_v1 FROM PUBLIC;
REVOKE ALL ON cdr_contract.custody_events_v1 FROM PUBLIC;

GRANT SELECT ON cdr_contract.source_files_v1 TO cdr_contract_reader;
GRANT SELECT ON cdr_contract.custody_events_v1 TO cdr_contract_reader;

DO $$
BEGIN
    IF EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_app') THEN
        REVOKE ALL ON cdr_contract.source_files_v1 FROM cdr_app;
        REVOKE ALL ON cdr_contract.custody_events_v1 FROM cdr_app;
    END IF;
END
$$;

COMMIT;
