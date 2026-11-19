-- Secure database ownership for the CDR import service (docs/10 #18, #31).
--
-- RUN AS A DBA (a superuser or a role with CREATEROLE that can transfer ownership),
-- ONCE per database, AFTER `alembic upgrade head` has created the tables:
--
--   psql -v ON_ERROR_STOP=1 -d cdr_analysis -f backend/scripts/db/secure_roles.sql
--   psql -d cdr_analysis -c "\password cdr_migrator"      -- set the migrator password
--
-- Result:
--   cdr_owner     NOLOGIN  owns all tables and trigger functions
--   cdr_migrator  LOGIN    member of cdr_owner; used only for migrations
--                          (.env: MIGRATION_DB_USER=cdr_migrator,
--                                 MIGRATION_DB_PASSWORD=..., MIGRATION_OWNER_ROLE=cdr_owner)
--   cdr_app       LOGIN    application: SELECT/INSERT, plus UPDATE only on processing
--                          columns; no DELETE/TRUNCATE, no DDL, cannot drop triggers
--
-- Idempotent: safe to re-run after new migrations (re-applies ownership and grants).
-- Edit the role names below if your environment uses different ones.
-- Verify afterwards as the application:  python -m app.security.db_audit

\set ON_ERROR_STOP on
BEGIN;

DO $$
BEGIN
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_owner') THEN
        CREATE ROLE cdr_owner NOLOGIN;
    END IF;
    IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'cdr_migrator') THEN
        CREATE ROLE cdr_migrator LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE;
    END IF;
END
$$;

GRANT cdr_owner TO cdr_migrator;
GRANT CONNECT ON DATABASE cdr_analysis TO cdr_owner, cdr_migrator;

-- Schema: only the owner may create objects.
GRANT USAGE, CREATE ON SCHEMA public TO cdr_owner;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM cdr_app;
GRANT USAGE ON SCHEMA public TO cdr_app;

-- Ownership of everything Developer 1's migrations created.
ALTER TABLE public.import_batches       OWNER TO cdr_owner;
ALTER TABLE public.source_files         OWNER TO cdr_owner;
ALTER TABLE public.cdr_records          OWNER TO cdr_owner;
ALTER TABLE public.validation_errors    OWNER TO cdr_owner;
ALTER TABLE public.duplicate_detections OWNER TO cdr_owner;
ALTER TABLE public.record_identities    OWNER TO cdr_owner;
ALTER TABLE public.case_registry        OWNER TO cdr_owner;
ALTER TABLE public.case_access          OWNER TO cdr_owner;
ALTER TABLE public.custody_events       OWNER TO cdr_owner;
ALTER TABLE public.alembic_version      OWNER TO cdr_owner;
ALTER FUNCTION public.custody_events_reject_modification() OWNER TO cdr_owner;
ALTER FUNCTION public.source_files_protect_evidence()      OWNER TO cdr_owner;

-- Application privileges: start from nothing, then grant the minimum.
REVOKE ALL ON public.import_batches, public.source_files, public.cdr_records,
              public.validation_errors, public.duplicate_detections,
              public.custody_events, public.record_identities, public.case_registry,
              public.case_access, public.alembic_version
    FROM cdr_app, PUBLIC;

GRANT SELECT, INSERT ON public.import_batches, public.source_files, public.cdr_records,
                        public.validation_errors, public.duplicate_detections,
                        public.custody_events, public.record_identities, public.case_registry,
                        public.case_access
    TO cdr_app;
GRANT SELECT ON public.alembic_version TO cdr_app;

-- Processing columns only (evidence columns stay immutable; triggers also enforce it).
GRANT UPDATE (status, total_rows, accepted_rows, rejected_rows, duplicate_rows,
              started_at, completed_at, notes,
              source_timezone, date_from, date_to, date_range_mode)
    ON public.import_batches TO cdr_app;
GRANT UPDATE (status, parse_options, source_timezone, total_rows, accepted_rows,
              rejected_rows, duplicate_rows, duplicate_of_file_id, error_code,
              error_message, processing_started_at, processing_completed_at)
    ON public.source_files TO cdr_app;

REVOKE ALL ON FUNCTION public.custody_events_reject_modification() FROM PUBLIC;
REVOKE ALL ON FUNCTION public.source_files_protect_evidence() FROM PUBLIC;

-- Future tables created by migrations (as cdr_owner) are readable by the app by
-- default; write grants must be added explicitly (re-run this script or extend it).
ALTER DEFAULT PRIVILEGES FOR ROLE cdr_owner IN SCHEMA public GRANT SELECT ON TABLES TO cdr_app;

COMMIT;
