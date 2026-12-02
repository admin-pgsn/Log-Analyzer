--
-- PostgreSQL database dump
--


-- Dumped from database version 17.12 (Debian 17.12-1.pgdg12+1)
-- Dumped by pg_dump version 17.12 (Debian 17.12-1.pgdg12+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET transaction_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SELECT pg_catalog.set_config('search_path', '', false);
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: cdr; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA cdr;


--
-- Name: vector; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS vector WITH SCHEMA public;


--
-- Name: EXTENSION vector; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';


--
-- Name: cdr_forbid_change_custody_events(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cdr_forbid_change_custody_events() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
            BEGIN
                RAISE EXCEPTION 'cdr.custody_events is append-only: updates and deletes are not allowed';
            END;
            $$;


--
-- Name: cdr_forbid_change_records(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cdr_forbid_change_records() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
            BEGIN
                RAISE EXCEPTION 'cdr.records is append-only: updates and deletes are not allowed';
            END;
            $$;


--
-- Name: cdr_import_batches_status_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cdr_import_batches_status_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF OLD.id IS DISTINCT FROM NEW.id OR
               OLD.case_family_id IS DISTINCT FROM NEW.case_family_id OR
               OLD.uploaded_by IS DISTINCT FROM NEW.uploaded_by OR
               OLD.file_name IS DISTINCT FROM NEW.file_name OR
               OLD.file_hash_sha256 IS DISTINCT FROM NEW.file_hash_sha256 OR
               OLD.record_format IS DISTINCT FROM NEW.record_format OR
               OLD.msisdn_rule IS DISTINCT FROM NEW.msisdn_rule OR
               OLD.source_timezone IS DISTINCT FROM NEW.source_timezone OR
               OLD.created_at IS DISTINCT FROM NEW.created_at THEN
                RAISE EXCEPTION 'cdr.import_batches: only status, counts, file_path, notes and completed_at may change';
            END IF;
            RETURN NEW;
        END;
        $$;


--
-- Name: cm_audit_chain(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_audit_chain() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    DECLARE
        last_seq bigint;
        last_hash text;
    BEGIN
        IF NEW.action NOT LIKE 'cm.%' THEN
            NEW.chain_seq := NULL; NEW.prev_hash := NULL; NEW.hash := NULL;  -- outside the chain
            RETURN NEW;
        END IF;
        PERFORM pg_advisory_xact_lock(724300107);  -- one transaction at a time extends the chain
        SELECT chain_seq, hash INTO last_seq, last_hash FROM audit_events
            WHERE chain_seq IS NOT NULL ORDER BY chain_seq DESC LIMIT 1;
        NEW.chain_seq := coalesce(last_seq, 0) + 1;
        NEW.prev_hash := coalesce(last_hash, repeat('0', 64));
        NEW.hash := cm_audit_hash(NEW.prev_hash, NEW);
        RETURN NEW;
    END $$;


--
-- Name: cm_audit_chain_permanent(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_audit_chain_permanent() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    BEGIN
        IF OLD.chain_seq IS NOT NULL THEN
            RAISE EXCEPTION 'Case Management: % of an audit event in the chain is not allowed: it is permanent', TG_OP
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF TG_OP = 'DELETE' THEN
            RETURN OLD;  -- events outside the chain follow their retention rule (Step 14.3)
        END IF;
        IF NEW.chain_seq IS NOT NULL OR NEW.hash IS NOT NULL OR NEW.action LIKE 'cm.%' THEN
            RAISE EXCEPTION 'Case Management: an audit event can''t be moved into the chain' USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: audit_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_events (
    id bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    user_id uuid,
    username character varying(64),
    action character varying(64) NOT NULL,
    outcome character varying(16) NOT NULL,
    target_type character varying(32),
    target_id character varying(128),
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    client_ip character varying(64),
    chain_seq bigint,
    prev_hash character varying(64),
    hash character varying(64),
    CONSTRAINT ck_audit_events_outcome_allowed CHECK (((outcome)::text = ANY ((ARRAY['success'::character varying, 'denied'::character varying, 'not_found'::character varying, 'rejected'::character varying, 'error'::character varying])::text[])))
);


--
-- Name: cm_audit_hash(text, public.audit_events); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_audit_hash(previous text, e public.audit_events) RETURNS text
    LANGUAGE sql STABLE
    AS $$
        SELECT encode(sha256(convert_to(concat_ws('|',
            previous, e.chain_seq::text, e.id::text,
            to_char(e.occurred_at AT TIME ZONE 'UTC', 'YYYY-MM-DD"T"HH24:MI:SS.US"Z"'),
            coalesce(e.user_id::text, ''), coalesce(e.username, ''), e.action, e.outcome,
            coalesce(e.target_type, ''), coalesce(e.target_id, ''), coalesce(e.client_ip, ''), e.details::text), 'UTF8')), 'hex')
    $$;


--
-- Name: cm_branch_head_moves_forward(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_branch_head_moves_forward() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF NEW.head_commit_id IS DISTINCT FROM OLD.head_commit_id THEN
                IF (SELECT status FROM case_repositories WHERE id = NEW.repository_id) IS DISTINCT FROM 'active' THEN
                    RAISE EXCEPTION 'Case Management: repository % is not active, so its branches cannot move', NEW.repository_id
                        USING ERRCODE = 'restrict_violation';
                END IF;
                IF NEW.head_commit_id IS NULL
                   OR (SELECT repository_id FROM repository_commits WHERE id = NEW.head_commit_id) IS DISTINCT FROM NEW.repository_id
                   OR (OLD.head_commit_id IS NOT NULL AND NOT EXISTS (
                        SELECT 1 FROM commit_parents WHERE commit_id = NEW.head_commit_id AND parent_commit_id = OLD.head_commit_id)) THEN
                    RAISE EXCEPTION 'Case Management: a branch head only moves forward, to a new commit of the same repository'
                        USING ERRCODE = 'restrict_violation';
                END IF;
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_case_entry_is_next(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_case_entry_is_next() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
    DECLARE
        last_seq integer;
        last_hash varchar(64);
    BEGIN
        SELECT seq, entry_hash INTO last_seq, last_hash FROM case_entries
            WHERE case_family_id = NEW.case_family_id ORDER BY seq DESC LIMIT 1;
        IF NEW.seq IS DISTINCT FROM COALESCE(last_seq, 0) + 1 OR NEW.prev_hash IS DISTINCT FROM last_hash THEN
            RAISE EXCEPTION 'Case Management: a history entry must be exactly the next one of its case'
                USING ERRCODE = 'check_violation';
        END IF;
        RETURN NEW;
    END $$;


--
-- Name: cm_commit_into_active_repository(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_commit_into_active_repository() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF (SELECT status FROM case_repositories WHERE id = NEW.repository_id) IS DISTINCT FROM 'active' THEN
                RAISE EXCEPTION 'Case Management: repository % is not active, so its history cannot change', NEW.repository_id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_evidence_version_in_its_case(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_evidence_version_in_its_case() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF (SELECT case_family_id FROM case_repositories WHERE id = NEW.repository_id)
                   IS DISTINCT FROM (SELECT case_family_id FROM evidence_items WHERE id = NEW.evidence_item_id)
               OR (SELECT repository_id FROM repository_commits WHERE id = NEW.commit_id) IS DISTINCT FROM NEW.repository_id THEN
                RAISE EXCEPTION 'Case Management: an evidence version must be added by a commit of a repository of its own case'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_forbid_change(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_forbid_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION 'Case Management: % on % is not allowed: these records are permanent', TG_OP, TG_TABLE_NAME
                USING ERRCODE = 'restrict_violation';
        END $$;


--
-- Name: cm_grant_runtime(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_grant_runtime() RETURNS void
    LANGUAGE plpgsql
    AS $$
        DECLARE
            t record;
            deletable text[] := ARRAY[
                'document_pages', 'document_chunks', 'document_provisions',
                'case_events', 'case_entities', 'uploads', 'upload_chunks',
                'case_access_grants', 'audit_events', 'user_mfa'
            ];
        BEGIN
            -- public schema (original logic)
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

            -- cdr schema: SELECT+INSERT on append-only tables; SELECT+INSERT+UPDATE on import_batches.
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
        END $$;


--
-- Name: cm_object_chunk_vectors_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_object_chunk_vectors_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        DECLARE
            changeable text[] := ARRAY['embedding', 'embedding_model', 'search_vector'];
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Case Management: DELETE on % is not allowed: these records are permanent', TG_TABLE_NAME
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (to_jsonb(OLD) - changeable) IS DISTINCT FROM (to_jsonb(NEW) - changeable) THEN
                RAISE EXCEPTION 'Case Management: on %, only embedding, embedding_model may change', TG_TABLE_NAME
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_organization_rules(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_organization_rules() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Case Management: DELETE on organizations is not allowed: these records are permanent'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (to_jsonb(OLD) - 'name' - 'code') IS DISTINCT FROM (to_jsonb(NEW) - 'name' - 'code') THEN
                RAISE EXCEPTION 'Case Management: on organizations, only name and code may change'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.code IS DISTINCT FROM OLD.code
               AND EXISTS (SELECT 1 FROM case_families WHERE organization_id = OLD.id) THEN
                RAISE EXCEPTION 'Case Management: organisation % already has cases, so its case-number prefix stays', OLD.code
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_parent_is_older(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_parent_is_older() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF NEW.commit_id = NEW.parent_commit_id
               OR (SELECT created_at FROM repository_commits WHERE id = NEW.parent_commit_id)
                  >= (SELECT created_at FROM repository_commits WHERE id = NEW.commit_id) THEN
                RAISE EXCEPTION 'Case Management: a commit''s parent must be an older commit'
                    USING ERRCODE = 'check_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_repository_status_rules(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_repository_status_rules() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF NEW.status IS DISTINCT FROM OLD.status
               AND ((OLD.kind = 'root' AND OLD.status = 'frozen') OR OLD.status IN ('superseded', 'archived')) THEN
                RAISE EXCEPTION 'Case Management: a % repository that is % stays so: work continues in a new clone', OLD.kind, OLD.status
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: cm_status_only(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.cm_status_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'Case Management: DELETE on % is not allowed: these records are permanent', TG_TABLE_NAME
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (to_jsonb(OLD) - TG_ARGV) IS DISTINCT FROM (to_jsonb(NEW) - TG_ARGV) THEN
                RAISE EXCEPTION 'Case Management: on %, only % may change', TG_TABLE_NAME, array_to_string(TG_ARGV, ', ')
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END $$;


--
-- Name: custody_events; Type: TABLE; Schema: cdr; Owner: -
--

CREATE TABLE cdr.custody_events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    import_batch_id uuid NOT NULL,
    event_type text NOT NULL,
    actor_id uuid,
    actor_type text DEFAULT 'system'::text NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_custody_events_cdr_custody_events_actor_type CHECK ((actor_type = ANY (ARRAY['user'::text, 'system'::text]))),
    CONSTRAINT ck_custody_events_cdr_custody_events_type CHECK ((event_type = ANY (ARRAY['received'::text, 'hashed'::text, 'stored'::text, 'processing_started'::text, 'processing_completed'::text, 'processing_failed'::text, 'integrity_verified'::text, 'integrity_failed'::text])))
);


--
-- Name: import_batches; Type: TABLE; Schema: cdr; Owner: -
--

CREATE TABLE cdr.import_batches (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    case_family_id uuid NOT NULL,
    uploaded_by uuid NOT NULL,
    file_name text NOT NULL,
    file_size_bytes bigint NOT NULL,
    file_hash_sha256 text NOT NULL,
    file_path text,
    record_format text NOT NULL,
    msisdn_rule text NOT NULL,
    source_timezone text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    total_rows integer,
    accepted_rows integer,
    rejected_rows integer,
    duplicate_rows integer,
    import_notes text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT ck_import_batches_cdr_import_batches_format CHECK ((record_format = ANY (ARRAY['csv'::text, 'xls'::text, 'xlsx'::text]))),
    CONSTRAINT ck_import_batches_cdr_import_batches_hash_len CHECK ((length(file_hash_sha256) = 64)),
    CONSTRAINT ck_import_batches_cdr_import_batches_rule CHECK ((msisdn_rule = ANY (ARRAY['np-msisdn.v1'::text, 'in-msisdn.v1'::text]))),
    CONSTRAINT ck_import_batches_cdr_import_batches_size_positive CHECK ((file_size_bytes > 0)),
    CONSTRAINT ck_import_batches_cdr_import_batches_status CHECK ((status = ANY (ARRAY['pending'::text, 'processing'::text, 'completed'::text, 'completed_with_errors'::text, 'failed'::text])))
);


--
-- Name: records; Type: TABLE; Schema: cdr; Owner: -
--

CREATE TABLE cdr.records (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    import_batch_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    source_row_number integer NOT NULL,
    record_fingerprint text NOT NULL,
    is_duplicate boolean DEFAULT false NOT NULL,
    a_party text,
    b_party text,
    a_party_canonical text,
    b_party_canonical text,
    msisdn_rule text,
    timestamp_local timestamp without time zone,
    timestamp_utc timestamp with time zone,
    timestamp_tz_source text,
    duration_seconds integer,
    call_type text,
    call_direction text,
    service_type text,
    imei text,
    imsi text,
    cell_id text,
    area_code text,
    operator text,
    network_type text,
    network_generation text,
    date_range_status text,
    source_values jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_records_cdr_records_direction CHECK (((call_direction IS NULL) OR (call_direction = ANY (ARRAY['incoming'::text, 'outgoing'::text])))),
    CONSTRAINT ck_records_cdr_records_duration CHECK (((duration_seconds IS NULL) OR (duration_seconds >= 0))),
    CONSTRAINT ck_records_cdr_records_fp_len CHECK ((length(record_fingerprint) = 64)),
    CONSTRAINT ck_records_cdr_records_gen CHECK (((network_generation IS NULL) OR (network_generation = ANY (ARRAY['2G'::text, '3G'::text, '4G'::text, '5G'::text])))),
    CONSTRAINT ck_records_cdr_records_row_positive CHECK ((source_row_number >= 1)),
    CONSTRAINT ck_records_cdr_records_service CHECK (((service_type IS NULL) OR (service_type = ANY (ARRAY['voice'::text, 'sms'::text, 'data'::text]))))
);


--
-- Name: validation_errors; Type: TABLE; Schema: cdr; Owner: -
--

CREATE TABLE cdr.validation_errors (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    import_batch_id uuid NOT NULL,
    source_row_number integer,
    field text,
    severity text DEFAULT 'error'::text NOT NULL,
    message text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_validation_errors_cdr_validation_errors_severity CHECK ((severity = ANY (ARRAY['error'::text, 'warning'::text])))
);


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: artifact_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.artifact_versions (
    id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    version_number integer NOT NULL,
    content jsonb NOT NULL,
    content_sha256 character varying(64) NOT NULL,
    derived_from jsonb DEFAULT '[]'::jsonb NOT NULL,
    author_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    change_note text
);


--
-- Name: artifacts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.artifacts (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    display_id character varying(32) NOT NULL,
    artifact_type character varying(32) NOT NULL,
    title character varying(300) NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    sealed boolean DEFAULT false NOT NULL,
    sealed_reason text,
    sealed_by uuid,
    sealed_at timestamp with time zone,
    folder_id uuid NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    withdrawn_reason text,
    withdrawn_by uuid,
    withdrawn_at timestamp with time zone,
    CONSTRAINT ck_artifacts_artifact_type_allowed CHECK (((artifact_type)::text = ANY ((ARRAY['case_summary'::character varying, 'official_references'::character varying, 'note'::character varying, 'analysis'::character varying, 'transcription'::character varying, 'timeline'::character varying, 'report'::character varying, 'import'::character varying, 'link'::character varying])::text[]))),
    CONSTRAINT ck_artifacts_status_allowed CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'withdrawn'::character varying])::text[])))
);


--
-- Name: audit_checkpoints; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_checkpoints (
    id bigint NOT NULL,
    chain_seq bigint NOT NULL,
    chain_hash character varying(64) NOT NULL,
    signature character varying(64) NOT NULL,
    key_id character varying(16) NOT NULL,
    reason character varying(16) NOT NULL,
    stored_sha256 character varying(64) NOT NULL,
    storage_key character varying(300) NOT NULL,
    created_by uuid,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_audit_checkpoints_reason_allowed CHECK (((reason)::text = ANY ((ARRAY['manual'::character varying, 'scheduled'::character varying])::text[])))
);


--
-- Name: audit_checkpoints_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.audit_checkpoints ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.audit_checkpoints_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: audit_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.audit_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.audit_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: authorization_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.authorization_events (
    id bigint NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid,
    user_id uuid NOT NULL,
    change character varying(32) NOT NULL,
    old_value character varying(64),
    new_value character varying(64),
    actor_id uuid NOT NULL,
    reason text,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_authorization_events_change_allowed CHECK (((change)::text = ANY ((ARRAY['membership_granted'::character varying, 'membership_revoked'::character varying, 'account_created'::character varying, 'role_changed'::character varying, 'station_granted'::character varying, 'station_revoked'::character varying, 'password_reset'::character varying, 'account_deactivated'::character varying, 'account_reactivated'::character varying, 'clearance_changed'::character varying])::text[])))
);


--
-- Name: authorization_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.authorization_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.authorization_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_access_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_access_grants (
    id bigint NOT NULL,
    case_id uuid NOT NULL,
    user_id uuid NOT NULL,
    reason text NOT NULL,
    granted_by character varying(64) NOT NULL,
    expires_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_access_grants_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_access_grants ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_access_grants_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_chat_reads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_chat_reads (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    thread character varying(40) NOT NULL,
    last_read_id bigint DEFAULT '0'::bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_documents; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_documents (
    id uuid NOT NULL,
    case_id uuid NOT NULL,
    doc_type character varying(64) NOT NULL,
    title text,
    language character varying(16),
    doc_date date,
    source_uri text NOT NULL,
    local_path text,
    mime_type character varying(128),
    sha256 character varying(64),
    page_count integer,
    extraction_status character varying(32) DEFAULT 'pending'::character varying NOT NULL,
    extraction_warnings jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    extractor character varying(64),
    extracted_at timestamp with time zone,
    CONSTRAINT ck_case_documents_extraction_status_allowed CHECK (((extraction_status)::text = ANY ((ARRAY['pending'::character varying, 'extracted'::character varying, 'needs_ocr'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: case_entities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_entities (
    id bigint NOT NULL,
    document_id uuid NOT NULL,
    case_id uuid NOT NULL,
    kind character varying(32) NOT NULL,
    value text NOT NULL,
    mentions integer NOT NULL,
    pages jsonb DEFAULT '[]'::jsonb NOT NULL
);


--
-- Name: case_entities_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_entities ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_entities_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_entries; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_entries (
    id bigint NOT NULL,
    case_family_id uuid NOT NULL,
    seq integer NOT NULL,
    kind character varying(24) NOT NULL,
    actor_id uuid NOT NULL,
    at timestamp with time zone NOT NULL,
    subject_type character varying(24),
    subject_id character varying(64),
    summary text NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    prev_hash character varying(64),
    entry_hash character varying(64) NOT NULL,
    CONSTRAINT ck_case_entries_kind_allowed CHECK (((kind)::text = ANY ((ARRAY['case_registered'::character varying, 'folder_added'::character varying, 'note_added'::character varying, 'note_revised'::character varying, 'evidence_added'::character varying, 'file_withdrawn'::character varying, 'file_sealed'::character varying, 'file_unsealed'::character varying, 'status_changed'::character varying, 'reference_added'::character varying, 'member_added'::character varying, 'member_removed'::character varying, 'lead_changed'::character varying, 'link_added'::character varying, 'import_added'::character varying, 'timeline_generated'::character varying, 'report_generated'::character varying, 'case_renumbered'::character varying])::text[])))
);


--
-- Name: case_entries_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_entries ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_entries_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_events (
    id bigint NOT NULL,
    case_id uuid NOT NULL,
    event_date date,
    date_text text,
    description text NOT NULL,
    document_id uuid,
    page_number integer,
    source_excerpt text,
    extraction_method character varying(32) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    event_type character varying(32) DEFAULT 'other'::character varying NOT NULL,
    CONSTRAINT ck_case_events_event_type_allowed CHECK (((event_type)::text = ANY ((ARRAY['judgment'::character varying, 'order_under_appeal'::character varying, 'dated_mention'::character varying, 'other'::character varying])::text[]))),
    CONSTRAINT ck_case_events_extraction_method_allowed CHECK (((extraction_method)::text = ANY ((ARRAY['source_field'::character varying, 'rule_based'::character varying, 'model'::character varying, 'manual'::character varying])::text[])))
);


--
-- Name: case_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_families; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_families (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    display_id character varying(32) NOT NULL,
    year integer NOT NULL,
    sequence integer NOT NULL,
    title character varying(300) NOT NULL,
    case_type character varying(64) NOT NULL,
    description text NOT NULL,
    priority character varying(16) NOT NULL,
    classification character varying(16) NOT NULL,
    jurisdiction character varying(200),
    supervisor_id uuid,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    workflow_status character varying(32) NOT NULL,
    official_status character varying(64),
    station_id uuid NOT NULL,
    description_html text,
    reported_by_unknown boolean DEFAULT false NOT NULL,
    reported_by_name character varying(200),
    reported_by_phone character varying(40),
    reported_by_email character varying(200),
    reported_by_address character varying(500),
    CONSTRAINT ck_case_families_classification_allowed CHECK (((classification)::text = ANY ((ARRAY['public'::character varying, 'internal'::character varying, 'restricted'::character varying, 'confidential'::character varying])::text[]))),
    CONSTRAINT ck_case_families_priority_allowed CHECK (((priority)::text = ANY ((ARRAY['low'::character varying, 'medium'::character varying, 'high'::character varying, 'critical'::character varying])::text[]))),
    CONSTRAINT ck_case_families_workflow_status_allowed CHECK (((workflow_status)::text = ANY ((ARRAY['registered'::character varying, 'open'::character varying, 'under_investigation'::character varying, 'pending_evidence'::character varying, 'pending_review'::character varying, 'approved_for_reporting'::character varying, 'investigation_completed'::character varying, 'closed'::character varying, 'archived'::character varying, 'reopened'::character varying])::text[])))
);


--
-- Name: case_folders; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_folders (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    name character varying(100) NOT NULL,
    system boolean DEFAULT false NOT NULL,
    added_by uuid NOT NULL,
    added_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_links (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    target_family_id uuid,
    knowledge_case_id uuid,
    link_type character varying(32) NOT NULL,
    reason text NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_case_links_link_type_allowed CHECK (((link_type)::text = ANY ((ARRAY['related'::character varying, 'same_person'::character varying, 'same_victim'::character varying, 'same_method'::character varying, 'shared_evidence'::character varying, 'same_place'::character varying, 'possible_duplicate'::character varying, 'part_of'::character varying])::text[]))),
    CONSTRAINT ck_case_links_not_itself CHECK (((target_family_id IS NULL) OR (target_family_id <> case_family_id))),
    CONSTRAINT ck_case_links_one_target CHECK (((target_family_id IS NULL) <> (knowledge_case_id IS NULL)))
);


--
-- Name: case_members; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_members (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    user_id uuid NOT NULL,
    role character varying(16) NOT NULL,
    granted_by uuid NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_by uuid,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_case_members_role_allowed CHECK (((role)::text = ANY ((ARRAY['lead'::character varying, 'sub_investigator'::character varying, 'analyst'::character varying, 'viewer'::character varying])::text[])))
);


--
-- Name: case_messages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_messages (
    id bigint NOT NULL,
    case_family_id uuid NOT NULL,
    sender_id uuid NOT NULL,
    recipient_id uuid,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_case_messages_body_length CHECK (((char_length(btrim(body)) >= 1) AND (char_length(btrim(body)) <= 4000))),
    CONSTRAINT ck_case_messages_not_to_oneself CHECK (((recipient_id IS NULL) OR (recipient_id <> sender_id)))
);


--
-- Name: case_messages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_messages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_messages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_number_changes; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_number_changes (
    id bigint NOT NULL,
    case_family_id uuid NOT NULL,
    organization_id uuid NOT NULL,
    old_number character varying(32) NOT NULL,
    new_number character varying(32) NOT NULL,
    reason text NOT NULL,
    changed_by uuid NOT NULL,
    changed_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_number_changes_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_number_changes ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_number_changes_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_official_references; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_official_references (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    ref_type character varying(32) NOT NULL,
    number character varying(64) NOT NULL,
    issuing_authority character varying(200),
    ref_date date,
    source character varying(64) DEFAULT 'manual'::character varying NOT NULL,
    recorded_by uuid NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_status_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_status_events (
    id bigint NOT NULL,
    case_family_id uuid NOT NULL,
    field character varying(16) NOT NULL,
    old_value character varying(64),
    new_value character varying(64) NOT NULL,
    actor_id uuid NOT NULL,
    reason text,
    at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_case_status_events_field_allowed CHECK (((field)::text = ANY ((ARRAY['workflow'::character varying, 'official'::character varying, 'seal'::character varying])::text[])))
);


--
-- Name: case_status_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_status_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_status_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: cases; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cases (
    id uuid NOT NULL,
    display_id character varying(64) NOT NULL,
    source_system character varying(64) NOT NULL,
    source_record_id character varying(256) NOT NULL,
    reference_numbers jsonb DEFAULT '{}'::jsonb NOT NULL,
    provenance jsonb DEFAULT '{}'::jsonb NOT NULL,
    last_ingestion_run_id uuid,
    title text,
    category text,
    court_or_agency text,
    status text,
    summary text,
    outcome text,
    outcome_source_field text,
    outcome_date date,
    primary_date date,
    primary_date_kind character varying(64),
    dates jsonb DEFAULT '[]'::jsonb NOT NULL,
    parties jsonb DEFAULT '[]'::jsonb NOT NULL,
    officials jsonb DEFAULT '[]'::jsonb NOT NULL,
    source_extra jsonb DEFAULT '{}'::jsonb NOT NULL,
    sensitivity character varying(16) NOT NULL,
    processing_status character varying(32) DEFAULT 'metadata_imported'::character varying NOT NULL,
    missing_fields jsonb DEFAULT '[]'::jsonb NOT NULL,
    warnings jsonb DEFAULT '[]'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_cases_processing_status_allowed CHECK (((processing_status)::text = ANY ((ARRAY['metadata_imported'::character varying, 'text_extracted'::character varying, 'indexed'::character varying, 'failed'::character varying])::text[]))),
    CONSTRAINT ck_cases_sensitivity_allowed CHECK (((sensitivity)::text = ANY ((ARRAY['public'::character varying, 'internal'::character varying, 'restricted'::character varying, 'confidential'::character varying])::text[])))
);


--
-- Name: chain_of_custody_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.chain_of_custody_events (
    id bigint NOT NULL,
    evidence_item_id uuid NOT NULL,
    evidence_version_id uuid NOT NULL,
    event_type character varying(16) NOT NULL,
    actor_id uuid NOT NULL,
    from_custodian_id uuid,
    from_custodian_name character varying(200),
    to_custodian_id uuid,
    to_custodian_name character varying(200),
    occurred_at timestamp with time zone NOT NULL,
    occurred_tz character varying(6),
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    reason text,
    method character varying(100),
    verification_sha256 character varying(64),
    related_event_id bigint,
    authorization_ref character varying(200),
    token_id character varying(64),
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    CONSTRAINT ck_chain_of_custody_events_event_type_allowed CHECK (((event_type)::text = ANY ((ARRAY['collected'::character varying, 'ingested'::character varying, 'transferred'::character varying, 'acknowledged'::character varying, 'declined'::character varying, 'accessed'::character varying, 'verified'::character varying, 'sealed'::character varying, 'unsealed'::character varying, 'exported'::character varying])::text[])))
);


--
-- Name: chain_of_custody_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.chain_of_custody_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.chain_of_custody_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: comments; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.comments (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    target_type character varying(16) NOT NULL,
    target_id character varying(64) NOT NULL,
    author_id uuid NOT NULL,
    body text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    replaces_comment_id uuid,
    CONSTRAINT ck_comments_target_type_allowed CHECK (((target_type)::text = ANY ((ARRAY['case'::character varying, 'evidence'::character varying, 'artifact'::character varying, 'task'::character varying])::text[])))
);


--
-- Name: document_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_chunks (
    id bigint NOT NULL,
    document_id uuid NOT NULL,
    case_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    page_start integer,
    page_end integer,
    text text NOT NULL,
    word_count integer NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, text)) STORED NOT NULL,
    embedding public.vector(384),
    embedding_model character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: document_chunks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.document_chunks ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.document_chunks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: document_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_pages (
    id bigint NOT NULL,
    document_id uuid NOT NULL,
    page_number integer,
    text text NOT NULL,
    char_count integer NOT NULL,
    needs_ocr boolean DEFAULT false NOT NULL
);


--
-- Name: document_pages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.document_pages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.document_pages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: document_provisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.document_provisions (
    id bigint NOT NULL,
    document_id uuid NOT NULL,
    case_id uuid NOT NULL,
    provision_key character varying(200) NOT NULL,
    label text NOT NULL,
    act text NOT NULL,
    kind character varying(16) NOT NULL,
    number character varying(32) NOT NULL,
    mention_count integer NOT NULL,
    pages jsonb DEFAULT '[]'::jsonb NOT NULL
);


--
-- Name: document_provisions_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.document_provisions ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.document_provisions_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: evidence_integrity_checks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evidence_integrity_checks (
    id bigint NOT NULL,
    object_sha256 character varying(64) NOT NULL,
    evidence_item_id uuid,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    checked_by uuid,
    trigger character varying(16) NOT NULL,
    result character varying(16) NOT NULL,
    computed_sha256 character varying(64),
    CONSTRAINT ck_evidence_integrity_checks_result_allowed CHECK (((result)::text = ANY ((ARRAY['match'::character varying, 'mismatch'::character varying, 'missing'::character varying])::text[]))),
    CONSTRAINT ck_evidence_integrity_checks_trigger_allowed CHECK (((trigger)::text = ANY ((ARRAY['manual'::character varying, 'scheduled'::character varying, 'download'::character varying, 'preview'::character varying, 'acknowledgement'::character varying, 'upload'::character varying, 'indexing'::character varying])::text[])))
);


--
-- Name: evidence_integrity_checks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.evidence_integrity_checks ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.evidence_integrity_checks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: evidence_items; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evidence_items (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    display_id character varying(32) NOT NULL,
    title character varying(300) NOT NULL,
    evidence_type character varying(64) NOT NULL,
    category character varying(16) NOT NULL,
    classification character varying(16) NOT NULL,
    description text,
    source character varying(300),
    collected_at timestamp with time zone,
    collected_tz character varying(6),
    collected_by character varying(200),
    collection_authority character varying(300),
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    sealed boolean DEFAULT false NOT NULL,
    sealed_reason text,
    sealed_by uuid,
    sealed_at timestamp with time zone,
    folder_id uuid NOT NULL,
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    withdrawn_reason text,
    withdrawn_by uuid,
    withdrawn_at timestamp with time zone,
    CONSTRAINT ck_evidence_items_category_allowed CHECK (((category)::text = ANY ((ARRAY['document'::character varying, 'image'::character varying, 'audio'::character varying, 'video'::character varying, 'archive'::character varying, 'text'::character varying, 'data'::character varying, 'executable'::character varying, 'binary'::character varying])::text[]))),
    CONSTRAINT ck_evidence_items_classification_allowed CHECK (((classification)::text = ANY ((ARRAY['public'::character varying, 'internal'::character varying, 'restricted'::character varying, 'confidential'::character varying])::text[]))),
    CONSTRAINT ck_evidence_items_status_allowed CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'withdrawn'::character varying])::text[])))
);


--
-- Name: evidence_objects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evidence_objects (
    sha256 character varying(64) NOT NULL,
    size_bytes bigint NOT NULL,
    mime_type character varying(100) NOT NULL,
    storage_backend character varying(16) NOT NULL,
    storage_key character varying(300) NOT NULL,
    stored_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: evidence_source_references; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evidence_source_references (
    id uuid NOT NULL,
    evidence_version_id uuid NOT NULL,
    source_system character varying(100) NOT NULL,
    source_record_id character varying(200),
    source_hash character varying(128),
    original_reference text,
    imported_by uuid NOT NULL,
    imported_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: evidence_versions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.evidence_versions (
    id uuid NOT NULL,
    evidence_item_id uuid NOT NULL,
    version_number integer DEFAULT 1 NOT NULL,
    object_sha256 character varying(64) NOT NULL,
    original_filename character varying(255) NOT NULL,
    display_filename character varying(255) NOT NULL,
    mime_type character varying(100) NOT NULL,
    declared_mime_type character varying(100),
    size_bytes bigint NOT NULL,
    active_content boolean NOT NULL,
    uploaded_by uuid NOT NULL,
    uploaded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_evidence_versions_original_only CHECK ((version_number = 1))
);


--
-- Name: idempotency_keys; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.idempotency_keys (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    key character varying(100) NOT NULL,
    endpoint character varying(200) NOT NULL,
    request_hash character varying(64) NOT NULL,
    status_code integer NOT NULL,
    response jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: idempotency_keys_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.idempotency_keys ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.idempotency_keys_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ingestion_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ingestion_runs (
    id uuid NOT NULL,
    source_system character varying(64) NOT NULL,
    connector_version character varying(32) NOT NULL,
    status character varying(16) DEFAULT 'running'::character varying NOT NULL,
    parameters jsonb DEFAULT '{}'::jsonb NOT NULL,
    stats jsonb DEFAULT '{}'::jsonb NOT NULL,
    error_summary text,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    CONSTRAINT ck_ingestion_runs_status_allowed CHECK (((status)::text = ANY ((ARRAY['running'::character varying, 'succeeded'::character varying, 'partial'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: integration_imports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_imports (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    source_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    artifact_version_id uuid NOT NULL,
    item_type character varying(16) NOT NULL,
    source_record_id character varying(200) NOT NULL,
    source_hash character varying(140) NOT NULL,
    payload_ref character varying(500),
    authority_ref character varying(300),
    observed_at timestamp with time zone,
    observed_tz character varying(6),
    observed_until timestamp with time zone,
    key_prefix character varying(16),
    imported_by uuid NOT NULL,
    imported_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_integration_imports_item_type_allowed CHECK (((item_type)::text = ANY ((ARRAY['log_event'::character varying, 'alert'::character varying, 'cdr_result'::character varying, 'ipdr_result'::character varying, 'osint'::character varying, 'indicator'::character varying, 'report'::character varying])::text[])))
);


--
-- Name: integration_indicators; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_indicators (
    id bigint NOT NULL,
    import_id uuid NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    indicator_type character varying(16) NOT NULL,
    value character varying(300) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_integration_indicators_indicator_type_allowed CHECK (((indicator_type)::text = ANY ((ARRAY['ip'::character varying, 'domain'::character varying, 'url'::character varying, 'email'::character varying, 'phone'::character varying, 'imei'::character varying, 'imsi'::character varying, 'account'::character varying, 'file_hash'::character varying])::text[])))
);


--
-- Name: integration_indicators_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.integration_indicators ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.integration_indicators_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: integration_source_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_source_events (
    id bigint NOT NULL,
    source_id uuid NOT NULL,
    event_type character varying(16) NOT NULL,
    actor_id uuid NOT NULL,
    reason text,
    key_prefix character varying(16),
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_integration_source_events_event_type_allowed CHECK (((event_type)::text = ANY ((ARRAY['registered'::character varying, 'disabled'::character varying, 'enabled'::character varying, 'key_rotated'::character varying])::text[])))
);


--
-- Name: integration_source_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.integration_source_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.integration_source_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: integration_sources; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.integration_sources (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    code character varying(64) NOT NULL,
    name character varying(200) NOT NULL,
    kind character varying(32) NOT NULL,
    description text,
    legal_basis text,
    allowed_item_types jsonb DEFAULT '[]'::jsonb NOT NULL,
    authority_required_for jsonb DEFAULT '[]'::jsonb NOT NULL,
    min_case_classification character varying(16) NOT NULL,
    fictional boolean DEFAULT false NOT NULL,
    status character varying(16) NOT NULL,
    key_hash character varying(64) NOT NULL,
    key_prefix character varying(16) NOT NULL,
    key_issued_at timestamp with time zone DEFAULT now() NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_integration_sources_kind_allowed CHECK (((kind)::text = ANY ((ARRAY['log_analyzer'::character varying, 'alerting'::character varying, 'telecom'::character varying, 'osint'::character varying, 'threat_intel'::character varying, 'forensic_lab'::character varying, 'other'::character varying])::text[]))),
    CONSTRAINT ck_integration_sources_min_case_classification_allowed CHECK (((min_case_classification)::text = ANY ((ARRAY['public'::character varying, 'internal'::character varying, 'restricted'::character varying, 'confidential'::character varying])::text[]))),
    CONSTRAINT ck_integration_sources_status_allowed CHECK (((status)::text = ANY ((ARRAY['enabled'::character varying, 'disabled'::character varying])::text[])))
);


--
-- Name: investigation_tasks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.investigation_tasks (
    id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    display_id character varying(32) NOT NULL,
    title character varying(300) NOT NULL,
    description text,
    assignee_id uuid,
    due_at timestamp with time zone,
    status character varying(16) NOT NULL,
    version integer DEFAULT 0 NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_investigation_tasks_status_allowed CHECK (((status)::text = ANY ((ARRAY['open'::character varying, 'in_progress'::character varying, 'done'::character varying, 'cancelled'::character varying])::text[])))
);


--
-- Name: job_runs; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.job_runs (
    id bigint NOT NULL,
    job character varying(32) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone DEFAULT now() NOT NULL,
    status character varying(16) NOT NULL,
    summary jsonb DEFAULT '{}'::jsonb NOT NULL,
    started_by uuid,
    CONSTRAINT ck_job_runs_status_allowed CHECK (((status)::text = ANY ((ARRAY['ok'::character varying, 'warning'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: job_runs_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.job_runs ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.job_runs_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: legal_holds; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.legal_holds (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    reason text NOT NULL,
    authority_ref character varying(300),
    placed_by uuid NOT NULL,
    placed_at timestamp with time zone DEFAULT now() NOT NULL,
    released_by uuid,
    released_at timestamp with time zone,
    release_reason text
);


--
-- Name: notifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.notifications (
    id bigint NOT NULL,
    user_id uuid NOT NULL,
    kind character varying(48) NOT NULL,
    case_family_id uuid,
    payload jsonb DEFAULT '{}'::jsonb NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    read_at timestamp with time zone
);


--
-- Name: notifications_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.notifications ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.notifications_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: object_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_chunks (
    id bigint NOT NULL,
    source_kind character varying(16) NOT NULL,
    sha256 character varying(64) NOT NULL,
    chunk_index integer NOT NULL,
    page_start integer,
    page_end integer,
    text text NOT NULL,
    word_count integer NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('english'::regconfig, text)) STORED NOT NULL,
    embedding public.vector(384),
    embedding_model character varying(128)
);


--
-- Name: object_chunks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.object_chunks ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.object_chunks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: object_pages; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_pages (
    id bigint NOT NULL,
    source_kind character varying(16) NOT NULL,
    sha256 character varying(64) NOT NULL,
    page_index integer NOT NULL,
    page_number integer,
    text text NOT NULL,
    needs_ocr boolean DEFAULT false NOT NULL
);


--
-- Name: object_pages_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.object_pages ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.object_pages_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: object_texts; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.object_texts (
    source_kind character varying(16) NOT NULL,
    sha256 character varying(64) NOT NULL,
    status character varying(16) NOT NULL,
    mime_type character varying(100),
    extractor character varying(64),
    page_count integer,
    char_count integer NOT NULL,
    chunk_count integer NOT NULL,
    scanned_pages jsonb DEFAULT '[]'::jsonb NOT NULL,
    provisions jsonb DEFAULT '[]'::jsonb NOT NULL,
    warnings jsonb DEFAULT '[]'::jsonb NOT NULL,
    processed_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_object_texts_source_kind_allowed CHECK (((source_kind)::text = ANY ((ARRAY['evidence'::character varying, 'artifact'::character varying])::text[]))),
    CONSTRAINT ck_object_texts_status_allowed CHECK (((status)::text = ANY ((ARRAY['indexed'::character varying, 'no_text'::character varying, 'unreadable'::character varying])::text[])))
);


--
-- Name: officer_registry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.officer_registry (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    officer_number character varying(32) NOT NULL,
    full_name character varying(200) NOT NULL,
    rank character varying(64) NOT NULL,
    station_id uuid NOT NULL,
    highest_role character varying(16) NOT NULL,
    created_by uuid,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_officer_registry_highest_role_allowed CHECK (((highest_role)::text = ANY ((ARRAY['super_admin'::character varying, 'administrator'::character varying, 'supervisor'::character varying, 'investigator'::character varying, 'sub_investigator'::character varying, 'analyst'::character varying, 'viewer'::character varying])::text[])))
);


--
-- Name: organizations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.organizations (
    id uuid NOT NULL,
    code character varying(8) NOT NULL,
    name character varying(200) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: police_stations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.police_stations (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    code character varying(16) NOT NULL,
    name character varying(200) NOT NULL,
    district character varying(200),
    status character varying(16) DEFAULT 'active'::character varying NOT NULL,
    created_by uuid,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_police_stations_status_allowed CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'inactive'::character varying])::text[])))
);


--
-- Name: report_downloads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_downloads (
    id bigint NOT NULL,
    report_export_id uuid NOT NULL,
    token_id character varying(64) NOT NULL,
    downloaded_by uuid NOT NULL,
    downloaded_at timestamp with time zone DEFAULT now() NOT NULL,
    verified_sha256 character varying(64)
);


--
-- Name: report_downloads_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.report_downloads ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.report_downloads_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: report_exports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_exports (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    artifact_id uuid NOT NULL,
    artifact_version_id uuid NOT NULL,
    report_type character varying(32) NOT NULL,
    purpose text NOT NULL,
    file_format character varying(8) NOT NULL,
    sha256 character varying(64) NOT NULL,
    size_bytes bigint NOT NULL,
    page_count integer NOT NULL,
    storage_backend character varying(16) NOT NULL,
    storage_key character varying(300) NOT NULL,
    withheld_entries integer NOT NULL,
    generated_by uuid NOT NULL,
    generated_at timestamp with time zone DEFAULT now() NOT NULL,
    subject_entry_seq integer NOT NULL,
    CONSTRAINT ck_report_exports_report_type_allowed CHECK (((report_type)::text = ANY ((ARRAY['case_report'::character varying, 'evidence_register'::character varying])::text[])))
);


--
-- Name: report_verifications; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.report_verifications (
    id bigint NOT NULL,
    report_export_id uuid,
    method character varying(16) NOT NULL,
    result character varying(16) NOT NULL,
    computed_sha256 character varying(64),
    checked_by uuid,
    checked_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_report_verifications_method_allowed CHECK (((method)::text = ANY ((ARRAY['stored_copy'::character varying, 'submitted_copy'::character varying])::text[]))),
    CONSTRAINT ck_report_verifications_result_allowed CHECK (((result)::text = ANY ((ARRAY['match'::character varying, 'mismatch'::character varying, 'missing'::character varying, 'unknown'::character varying])::text[])))
);


--
-- Name: report_verifications_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.report_verifications ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.report_verifications_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: retention_decisions; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.retention_decisions (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    case_family_id uuid NOT NULL,
    policy_id uuid,
    action character varying(16) NOT NULL,
    reason text NOT NULL,
    review_on date,
    transfer_to character varying(300),
    proposed_by uuid NOT NULL,
    proposed_at timestamp with time zone DEFAULT now() NOT NULL,
    status character varying(16) NOT NULL,
    decided_by uuid,
    decided_at timestamp with time zone,
    decision_note text,
    CONSTRAINT ck_retention_decisions_action_allowed CHECK (((action)::text = ANY ((ARRAY['retain'::character varying, 'archive'::character varying, 'transfer'::character varying, 'dispose'::character varying])::text[]))),
    CONSTRAINT ck_retention_decisions_status_allowed CHECK (((status)::text = ANY ((ARRAY['proposed'::character varying, 'approved'::character varying, 'rejected'::character varying, 'withdrawn'::character varying])::text[]))),
    CONSTRAINT ck_retention_decisions_two_people CHECK (((decided_by IS NULL) OR (decided_by <> proposed_by)))
);


--
-- Name: retention_policies; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.retention_policies (
    id uuid NOT NULL,
    organization_id uuid NOT NULL,
    code character varying(64) NOT NULL,
    name character varying(200) NOT NULL,
    description text,
    review_after_years integer NOT NULL,
    case_types jsonb DEFAULT '[]'::jsonb NOT NULL,
    legal_basis text NOT NULL,
    status character varying(16) NOT NULL,
    created_by uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_retention_policies_status_allowed CHECK (((status)::text = ANY ((ARRAY['active'::character varying, 'retired'::character varying])::text[])))
);


--
-- Name: task_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.task_events (
    id bigint NOT NULL,
    task_id uuid NOT NULL,
    field character varying(16) NOT NULL,
    old_value character varying(64),
    new_value character varying(64),
    actor_id uuid NOT NULL,
    reason text,
    at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: task_events_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.task_events ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.task_events_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: upload_chunks; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.upload_chunks (
    id bigint NOT NULL,
    upload_id uuid NOT NULL,
    chunk_index integer NOT NULL,
    page_start integer,
    page_end integer,
    text text NOT NULL,
    word_count integer NOT NULL,
    embedding public.vector(384),
    embedding_model character varying(128)
);


--
-- Name: upload_chunks_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.upload_chunks ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.upload_chunks_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: uploads; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.uploads (
    id uuid NOT NULL,
    original_filename text NOT NULL,
    stored_path text NOT NULL,
    sha256 character varying(64) NOT NULL,
    mime_type character varying(128) NOT NULL,
    size_bytes integer NOT NULL,
    page_count integer,
    provisions jsonb DEFAULT '[]'::jsonb NOT NULL,
    warnings jsonb DEFAULT '[]'::jsonb NOT NULL,
    owner_id character varying(128),
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: user_mfa; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_mfa (
    user_id uuid NOT NULL,
    secret_encrypted text NOT NULL,
    confirmed_at timestamp with time zone,
    last_step bigint,
    created_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: user_stations; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_stations (
    id uuid NOT NULL,
    user_id uuid NOT NULL,
    station_id uuid NOT NULL,
    assigned_by uuid,
    assigned_at timestamp with time zone DEFAULT now() NOT NULL,
    revoked_by uuid,
    revoked_at timestamp with time zone
);


--
-- Name: users; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.users (
    id uuid NOT NULL,
    username character varying(64) NOT NULL,
    display_name character varying(128) NOT NULL,
    password_hash text NOT NULL,
    role character varying(16) NOT NULL,
    clearance character varying(16) NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    failed_logins integer DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    last_login_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    organization_id uuid,
    org_role character varying(16) DEFAULT 'viewer'::character varying NOT NULL,
    officer_id uuid,
    org_role_since timestamp with time zone,
    must_change_password boolean DEFAULT false NOT NULL,
    email character varying(200),
    phone character varying(40),
    job_title character varying(100),
    profile_updated_at timestamp with time zone,
    photo_data bytea,
    photo_updated_at timestamp with time zone,
    CONSTRAINT ck_users_clearance_allowed CHECK (((clearance)::text = ANY ((ARRAY['public'::character varying, 'internal'::character varying, 'restricted'::character varying, 'confidential'::character varying])::text[]))),
    CONSTRAINT ck_users_org_role_allowed CHECK (((org_role)::text = ANY ((ARRAY['super_admin'::character varying, 'administrator'::character varying, 'supervisor'::character varying, 'investigator'::character varying, 'sub_investigator'::character varying, 'analyst'::character varying, 'viewer'::character varying])::text[]))),
    CONSTRAINT ck_users_role_allowed CHECK (((role)::text = ANY ((ARRAY['viewer'::character varying, 'analyst'::character varying, 'admin'::character varying])::text[])))
);


--
-- Name: custody_events pk_custody_events; Type: CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.custody_events
    ADD CONSTRAINT pk_custody_events PRIMARY KEY (id);


--
-- Name: import_batches pk_import_batches; Type: CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.import_batches
    ADD CONSTRAINT pk_import_batches PRIMARY KEY (id);


--
-- Name: records pk_records; Type: CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.records
    ADD CONSTRAINT pk_records PRIMARY KEY (id);


--
-- Name: validation_errors pk_validation_errors; Type: CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.validation_errors
    ADD CONSTRAINT pk_validation_errors PRIMARY KEY (id);


--
-- Name: records uq_cdr_records_batch_row; Type: CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.records
    ADD CONSTRAINT uq_cdr_records_batch_row UNIQUE (import_batch_id, source_row_number);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: artifact_versions pk_artifact_versions; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifact_versions
    ADD CONSTRAINT pk_artifact_versions PRIMARY KEY (id);


--
-- Name: artifacts pk_artifacts; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT pk_artifacts PRIMARY KEY (id);


--
-- Name: audit_checkpoints pk_audit_checkpoints; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_checkpoints
    ADD CONSTRAINT pk_audit_checkpoints PRIMARY KEY (id);


--
-- Name: audit_events pk_audit_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events
    ADD CONSTRAINT pk_audit_events PRIMARY KEY (id);


--
-- Name: authorization_events pk_authorization_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.authorization_events
    ADD CONSTRAINT pk_authorization_events PRIMARY KEY (id);


--
-- Name: case_access_grants pk_case_access_grants; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access_grants
    ADD CONSTRAINT pk_case_access_grants PRIMARY KEY (id);


--
-- Name: case_chat_reads pk_case_chat_reads; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_chat_reads
    ADD CONSTRAINT pk_case_chat_reads PRIMARY KEY (id);


--
-- Name: case_documents pk_case_documents; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_documents
    ADD CONSTRAINT pk_case_documents PRIMARY KEY (id);


--
-- Name: case_entities pk_case_entities; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entities
    ADD CONSTRAINT pk_case_entities PRIMARY KEY (id);


--
-- Name: case_entries pk_case_entries; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entries
    ADD CONSTRAINT pk_case_entries PRIMARY KEY (id);


--
-- Name: case_events pk_case_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_events
    ADD CONSTRAINT pk_case_events PRIMARY KEY (id);


--
-- Name: case_families pk_case_families; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT pk_case_families PRIMARY KEY (id);


--
-- Name: case_folders pk_case_folders; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_folders
    ADD CONSTRAINT pk_case_folders PRIMARY KEY (id);


--
-- Name: case_links pk_case_links; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT pk_case_links PRIMARY KEY (id);


--
-- Name: case_members pk_case_members; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_members
    ADD CONSTRAINT pk_case_members PRIMARY KEY (id);


--
-- Name: case_messages pk_case_messages; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_messages
    ADD CONSTRAINT pk_case_messages PRIMARY KEY (id);


--
-- Name: case_number_changes pk_case_number_changes; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_number_changes
    ADD CONSTRAINT pk_case_number_changes PRIMARY KEY (id);


--
-- Name: case_official_references pk_case_official_references; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_official_references
    ADD CONSTRAINT pk_case_official_references PRIMARY KEY (id);


--
-- Name: case_status_events pk_case_status_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_status_events
    ADD CONSTRAINT pk_case_status_events PRIMARY KEY (id);


--
-- Name: cases pk_cases; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cases
    ADD CONSTRAINT pk_cases PRIMARY KEY (id);


--
-- Name: chain_of_custody_events pk_chain_of_custody_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT pk_chain_of_custody_events PRIMARY KEY (id);


--
-- Name: comments pk_comments; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comments
    ADD CONSTRAINT pk_comments PRIMARY KEY (id);


--
-- Name: document_chunks pk_document_chunks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT pk_document_chunks PRIMARY KEY (id);


--
-- Name: document_pages pk_document_pages; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_pages
    ADD CONSTRAINT pk_document_pages PRIMARY KEY (id);


--
-- Name: document_provisions pk_document_provisions; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_provisions
    ADD CONSTRAINT pk_document_provisions PRIMARY KEY (id);


--
-- Name: evidence_integrity_checks pk_evidence_integrity_checks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_integrity_checks
    ADD CONSTRAINT pk_evidence_integrity_checks PRIMARY KEY (id);


--
-- Name: evidence_items pk_evidence_items; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT pk_evidence_items PRIMARY KEY (id);


--
-- Name: evidence_objects pk_evidence_objects; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_objects
    ADD CONSTRAINT pk_evidence_objects PRIMARY KEY (sha256);


--
-- Name: evidence_source_references pk_evidence_source_references; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_source_references
    ADD CONSTRAINT pk_evidence_source_references PRIMARY KEY (id);


--
-- Name: evidence_versions pk_evidence_versions; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_versions
    ADD CONSTRAINT pk_evidence_versions PRIMARY KEY (id);


--
-- Name: idempotency_keys pk_idempotency_keys; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT pk_idempotency_keys PRIMARY KEY (id);


--
-- Name: ingestion_runs pk_ingestion_runs; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ingestion_runs
    ADD CONSTRAINT pk_ingestion_runs PRIMARY KEY (id);


--
-- Name: integration_imports pk_integration_imports; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT pk_integration_imports PRIMARY KEY (id);


--
-- Name: integration_indicators pk_integration_indicators; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_indicators
    ADD CONSTRAINT pk_integration_indicators PRIMARY KEY (id);


--
-- Name: integration_source_events pk_integration_source_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_source_events
    ADD CONSTRAINT pk_integration_source_events PRIMARY KEY (id);


--
-- Name: integration_sources pk_integration_sources; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_sources
    ADD CONSTRAINT pk_integration_sources PRIMARY KEY (id);


--
-- Name: investigation_tasks pk_investigation_tasks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.investigation_tasks
    ADD CONSTRAINT pk_investigation_tasks PRIMARY KEY (id);


--
-- Name: job_runs pk_job_runs; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.job_runs
    ADD CONSTRAINT pk_job_runs PRIMARY KEY (id);


--
-- Name: legal_holds pk_legal_holds; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legal_holds
    ADD CONSTRAINT pk_legal_holds PRIMARY KEY (id);


--
-- Name: notifications pk_notifications; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT pk_notifications PRIMARY KEY (id);


--
-- Name: object_chunks pk_object_chunks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_chunks
    ADD CONSTRAINT pk_object_chunks PRIMARY KEY (id);


--
-- Name: object_pages pk_object_pages; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_pages
    ADD CONSTRAINT pk_object_pages PRIMARY KEY (id);


--
-- Name: object_texts pk_object_texts; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_texts
    ADD CONSTRAINT pk_object_texts PRIMARY KEY (source_kind, sha256);


--
-- Name: officer_registry pk_officer_registry; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.officer_registry
    ADD CONSTRAINT pk_officer_registry PRIMARY KEY (id);


--
-- Name: organizations pk_organizations; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT pk_organizations PRIMARY KEY (id);


--
-- Name: police_stations pk_police_stations; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.police_stations
    ADD CONSTRAINT pk_police_stations PRIMARY KEY (id);


--
-- Name: report_downloads pk_report_downloads; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_downloads
    ADD CONSTRAINT pk_report_downloads PRIMARY KEY (id);


--
-- Name: report_exports pk_report_exports; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT pk_report_exports PRIMARY KEY (id);


--
-- Name: report_verifications pk_report_verifications; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_verifications
    ADD CONSTRAINT pk_report_verifications PRIMARY KEY (id);


--
-- Name: retention_decisions pk_retention_decisions; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT pk_retention_decisions PRIMARY KEY (id);


--
-- Name: retention_policies pk_retention_policies; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_policies
    ADD CONSTRAINT pk_retention_policies PRIMARY KEY (id);


--
-- Name: task_events pk_task_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_events
    ADD CONSTRAINT pk_task_events PRIMARY KEY (id);


--
-- Name: upload_chunks pk_upload_chunks; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.upload_chunks
    ADD CONSTRAINT pk_upload_chunks PRIMARY KEY (id);


--
-- Name: uploads pk_uploads; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.uploads
    ADD CONSTRAINT pk_uploads PRIMARY KEY (id);


--
-- Name: user_mfa pk_user_mfa; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_mfa
    ADD CONSTRAINT pk_user_mfa PRIMARY KEY (user_id);


--
-- Name: user_stations pk_user_stations; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_stations
    ADD CONSTRAINT pk_user_stations PRIMARY KEY (id);


--
-- Name: users pk_users; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT pk_users PRIMARY KEY (id);


--
-- Name: artifact_versions uq_artifact_versions_artifact_id_version_number; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifact_versions
    ADD CONSTRAINT uq_artifact_versions_artifact_id_version_number UNIQUE (artifact_id, version_number);


--
-- Name: artifacts uq_artifacts_case_family_id_display_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT uq_artifacts_case_family_id_display_id UNIQUE (case_family_id, display_id);


--
-- Name: audit_checkpoints uq_audit_checkpoints_chain_seq; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_checkpoints
    ADD CONSTRAINT uq_audit_checkpoints_chain_seq UNIQUE (chain_seq);


--
-- Name: audit_events uq_audit_events_chain_seq; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events
    ADD CONSTRAINT uq_audit_events_chain_seq UNIQUE (chain_seq);


--
-- Name: case_access_grants uq_case_access_grants_case_id_user_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access_grants
    ADD CONSTRAINT uq_case_access_grants_case_id_user_id UNIQUE (case_id, user_id);


--
-- Name: case_chat_reads uq_case_chat_reads_user_id_case_family_id_thread; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_chat_reads
    ADD CONSTRAINT uq_case_chat_reads_user_id_case_family_id_thread UNIQUE (user_id, case_family_id, thread);


--
-- Name: case_documents uq_case_documents_case_id_source_uri; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_documents
    ADD CONSTRAINT uq_case_documents_case_id_source_uri UNIQUE (case_id, source_uri);


--
-- Name: case_entities uq_case_entities_document_id_kind_value; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entities
    ADD CONSTRAINT uq_case_entities_document_id_kind_value UNIQUE (document_id, kind, value);


--
-- Name: case_entries uq_case_entries_case_family_id_seq; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entries
    ADD CONSTRAINT uq_case_entries_case_family_id_seq UNIQUE (case_family_id, seq);


--
-- Name: case_families uq_case_families_organization_id_display_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT uq_case_families_organization_id_display_id UNIQUE (organization_id, display_id);


--
-- Name: case_families uq_case_families_organization_id_year_sequence; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT uq_case_families_organization_id_year_sequence UNIQUE (organization_id, year, sequence);


--
-- Name: case_links uq_case_links_artifact_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT uq_case_links_artifact_id UNIQUE (artifact_id);


--
-- Name: cases uq_cases_display_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cases
    ADD CONSTRAINT uq_cases_display_id UNIQUE (display_id);


--
-- Name: cases uq_cases_source_system_source_record_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cases
    ADD CONSTRAINT uq_cases_source_system_source_record_id UNIQUE (source_system, source_record_id);


--
-- Name: chain_of_custody_events uq_chain_of_custody_events_token_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT uq_chain_of_custody_events_token_id UNIQUE (token_id);


--
-- Name: document_chunks uq_document_chunks_document_id_chunk_index; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT uq_document_chunks_document_id_chunk_index UNIQUE (document_id, chunk_index);


--
-- Name: document_pages uq_document_pages_document_id_page_number; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_pages
    ADD CONSTRAINT uq_document_pages_document_id_page_number UNIQUE (document_id, page_number);


--
-- Name: document_provisions uq_document_provisions_document_id_provision_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_provisions
    ADD CONSTRAINT uq_document_provisions_document_id_provision_key UNIQUE (document_id, provision_key);


--
-- Name: evidence_items uq_evidence_items_case_family_id_display_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT uq_evidence_items_case_family_id_display_id UNIQUE (case_family_id, display_id);


--
-- Name: evidence_versions uq_evidence_versions_evidence_item_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_versions
    ADD CONSTRAINT uq_evidence_versions_evidence_item_id UNIQUE (evidence_item_id);


--
-- Name: idempotency_keys uq_idempotency_keys_user_id_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT uq_idempotency_keys_user_id_key UNIQUE (user_id, key);


--
-- Name: integration_imports uq_integration_imports_artifact_version_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT uq_integration_imports_artifact_version_id UNIQUE (artifact_version_id);


--
-- Name: integration_indicators uq_integration_indicators_import_id_indicator_type_value; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_indicators
    ADD CONSTRAINT uq_integration_indicators_import_id_indicator_type_value UNIQUE (import_id, indicator_type, value);


--
-- Name: integration_sources uq_integration_sources_key_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_sources
    ADD CONSTRAINT uq_integration_sources_key_hash UNIQUE (key_hash);


--
-- Name: integration_sources uq_integration_sources_organization_id_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_sources
    ADD CONSTRAINT uq_integration_sources_organization_id_code UNIQUE (organization_id, code);


--
-- Name: investigation_tasks uq_investigation_tasks_case_family_id_display_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.investigation_tasks
    ADD CONSTRAINT uq_investigation_tasks_case_family_id_display_id UNIQUE (case_family_id, display_id);


--
-- Name: object_chunks uq_object_chunks_source_kind_sha256_chunk_index; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_chunks
    ADD CONSTRAINT uq_object_chunks_source_kind_sha256_chunk_index UNIQUE (source_kind, sha256, chunk_index);


--
-- Name: object_pages uq_object_pages_source_kind_sha256_page_index; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_pages
    ADD CONSTRAINT uq_object_pages_source_kind_sha256_page_index UNIQUE (source_kind, sha256, page_index);


--
-- Name: officer_registry uq_officer_registry_organization_id_officer_number; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.officer_registry
    ADD CONSTRAINT uq_officer_registry_organization_id_officer_number UNIQUE (organization_id, officer_number);


--
-- Name: organizations uq_organizations_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.organizations
    ADD CONSTRAINT uq_organizations_code UNIQUE (code);


--
-- Name: police_stations uq_police_stations_organization_id_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.police_stations
    ADD CONSTRAINT uq_police_stations_organization_id_code UNIQUE (organization_id, code);


--
-- Name: report_downloads uq_report_downloads_token_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_downloads
    ADD CONSTRAINT uq_report_downloads_token_id UNIQUE (token_id);


--
-- Name: report_exports uq_report_exports_artifact_version_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT uq_report_exports_artifact_version_id UNIQUE (artifact_version_id);


--
-- Name: retention_policies uq_retention_policies_organization_id_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_policies
    ADD CONSTRAINT uq_retention_policies_organization_id_code UNIQUE (organization_id, code);


--
-- Name: upload_chunks uq_upload_chunks_upload_id_chunk_index; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.upload_chunks
    ADD CONSTRAINT uq_upload_chunks_upload_id_chunk_index UNIQUE (upload_id, chunk_index);


--
-- Name: users uq_users_officer_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT uq_users_officer_id UNIQUE (officer_id);


--
-- Name: users uq_users_username; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT uq_users_username UNIQUE (username);


--
-- Name: ix_cdr_custody_events_batch; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_custody_events_batch ON cdr.custody_events USING btree (import_batch_id);


--
-- Name: ix_cdr_import_batches_case; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_import_batches_case ON cdr.import_batches USING btree (case_family_id);


--
-- Name: ix_cdr_import_batches_user; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_import_batches_user ON cdr.import_batches USING btree (uploaded_by);


--
-- Name: ix_cdr_records_batch; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_records_batch ON cdr.records USING btree (import_batch_id);


--
-- Name: ix_cdr_records_case_a; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_records_case_a ON cdr.records USING btree (case_family_id, a_party_canonical);


--
-- Name: ix_cdr_records_case_b; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_records_case_b ON cdr.records USING btree (case_family_id, b_party_canonical);


--
-- Name: ix_cdr_records_case_ts; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_records_case_ts ON cdr.records USING btree (case_family_id, timestamp_utc);


--
-- Name: ix_cdr_records_fp; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_records_fp ON cdr.records USING btree (case_family_id, record_fingerprint);


--
-- Name: ix_cdr_validation_errors_batch; Type: INDEX; Schema: cdr; Owner: -
--

CREATE INDEX ix_cdr_validation_errors_batch ON cdr.validation_errors USING btree (import_batch_id);


--
-- Name: ix_artifact_versions_artifact_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_artifact_versions_artifact_id ON public.artifact_versions USING btree (artifact_id);


--
-- Name: ix_artifact_versions_derived_from; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_artifact_versions_derived_from ON public.artifact_versions USING gin (derived_from);


--
-- Name: ix_artifacts_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_artifacts_case_family_id ON public.artifacts USING btree (case_family_id);


--
-- Name: ix_artifacts_folder_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_artifacts_folder_id ON public.artifacts USING btree (folder_id);


--
-- Name: ix_audit_events_action; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_events_action ON public.audit_events USING btree (action);


--
-- Name: ix_audit_events_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_events_occurred_at ON public.audit_events USING btree (occurred_at);


--
-- Name: ix_audit_events_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_audit_events_user_id ON public.audit_events USING btree (user_id);


--
-- Name: ix_authorization_events_case; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_authorization_events_case ON public.authorization_events USING btree (case_family_id, id);


--
-- Name: ix_authorization_events_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_authorization_events_user_id ON public.authorization_events USING btree (user_id);


--
-- Name: ix_case_access_grants_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_access_grants_case_id ON public.case_access_grants USING btree (case_id);


--
-- Name: ix_case_access_grants_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_access_grants_user_id ON public.case_access_grants USING btree (user_id);


--
-- Name: ix_case_documents_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_documents_case_id ON public.case_documents USING btree (case_id);


--
-- Name: ix_case_entities_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_entities_case_id ON public.case_entities USING btree (case_id);


--
-- Name: ix_case_entities_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_entities_document_id ON public.case_entities USING btree (document_id);


--
-- Name: ix_case_entries_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_entries_case_family_id ON public.case_entries USING btree (case_family_id);


--
-- Name: ix_case_events_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_events_case_id ON public.case_events USING btree (case_id);


--
-- Name: ix_case_families_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_families_organization_id ON public.case_families USING btree (organization_id);


--
-- Name: ix_case_families_station_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_families_station_id ON public.case_families USING btree (station_id);


--
-- Name: ix_case_folders_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_folders_case_family_id ON public.case_folders USING btree (case_family_id);


--
-- Name: ix_case_links_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_links_case_family_id ON public.case_links USING btree (case_family_id);


--
-- Name: ix_case_links_target_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_links_target_family_id ON public.case_links USING btree (target_family_id);


--
-- Name: ix_case_members_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_members_case_family_id ON public.case_members USING btree (case_family_id);


--
-- Name: ix_case_members_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_members_user_id ON public.case_members USING btree (user_id);


--
-- Name: ix_case_messages_case; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_messages_case ON public.case_messages USING btree (case_family_id, id);


--
-- Name: ix_case_messages_direct; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_messages_direct ON public.case_messages USING btree (case_family_id, sender_id, recipient_id, id);


--
-- Name: ix_case_number_changes_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_number_changes_case_family_id ON public.case_number_changes USING btree (case_family_id);


--
-- Name: ix_case_number_changes_old; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_number_changes_old ON public.case_number_changes USING btree (organization_id, old_number);


--
-- Name: ix_case_official_references_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_official_references_case_family_id ON public.case_official_references USING btree (case_family_id);


--
-- Name: ix_case_status_events_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_status_events_case_family_id ON public.case_status_events USING btree (case_family_id);


--
-- Name: ix_cases_primary_date; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cases_primary_date ON public.cases USING btree (primary_date);


--
-- Name: ix_cases_sensitivity; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cases_sensitivity ON public.cases USING btree (sensitivity);


--
-- Name: ix_cases_source_system; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cases_source_system ON public.cases USING btree (source_system);


--
-- Name: ix_chain_of_custody_events_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_chain_of_custody_events_item ON public.chain_of_custody_events USING btree (evidence_item_id, id);


--
-- Name: ix_comments_target; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_comments_target ON public.comments USING btree (case_family_id, target_type, target_id);


--
-- Name: ix_document_chunks_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_case_id ON public.document_chunks USING btree (case_id);


--
-- Name: ix_document_chunks_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_document_id ON public.document_chunks USING btree (document_id);


--
-- Name: ix_document_chunks_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_embedding_hnsw ON public.document_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: ix_document_chunks_search_vector; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_chunks_search_vector ON public.document_chunks USING gin (search_vector);


--
-- Name: ix_document_pages_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_pages_document_id ON public.document_pages USING btree (document_id);


--
-- Name: ix_document_provisions_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_provisions_case_id ON public.document_provisions USING btree (case_id);


--
-- Name: ix_document_provisions_document_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_provisions_document_id ON public.document_provisions USING btree (document_id);


--
-- Name: ix_document_provisions_provision_key; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_document_provisions_provision_key ON public.document_provisions USING btree (provision_key);


--
-- Name: ix_evidence_integrity_checks_item; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_integrity_checks_item ON public.evidence_integrity_checks USING btree (evidence_item_id, id);


--
-- Name: ix_evidence_integrity_checks_object; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_integrity_checks_object ON public.evidence_integrity_checks USING btree (object_sha256, checked_at);


--
-- Name: ix_evidence_items_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_items_case_family_id ON public.evidence_items USING btree (case_family_id);


--
-- Name: ix_evidence_items_folder_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_items_folder_id ON public.evidence_items USING btree (folder_id);


--
-- Name: ix_evidence_source_references_evidence_version_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_source_references_evidence_version_id ON public.evidence_source_references USING btree (evidence_version_id);


--
-- Name: ix_evidence_versions_object_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_evidence_versions_object_sha256 ON public.evidence_versions USING btree (object_sha256);


--
-- Name: ix_integration_imports_artifact_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_imports_artifact_id ON public.integration_imports USING btree (artifact_id);


--
-- Name: ix_integration_imports_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_imports_case_family_id ON public.integration_imports USING btree (case_family_id);


--
-- Name: ix_integration_imports_record; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_imports_record ON public.integration_imports USING btree (case_family_id, source_id, source_record_id);


--
-- Name: ix_integration_imports_source_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_imports_source_id ON public.integration_imports USING btree (source_id);


--
-- Name: ix_integration_indicators_import_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_indicators_import_id ON public.integration_indicators USING btree (import_id);


--
-- Name: ix_integration_indicators_value; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_indicators_value ON public.integration_indicators USING btree (organization_id, indicator_type, value);


--
-- Name: ix_integration_source_events_source; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_integration_source_events_source ON public.integration_source_events USING btree (source_id, id);


--
-- Name: ix_investigation_tasks_assignee_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_investigation_tasks_assignee_id ON public.investigation_tasks USING btree (assignee_id);


--
-- Name: ix_investigation_tasks_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_investigation_tasks_case_family_id ON public.investigation_tasks USING btree (case_family_id);


--
-- Name: ix_job_runs_job; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_job_runs_job ON public.job_runs USING btree (job, started_at);


--
-- Name: ix_legal_holds_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_legal_holds_case_family_id ON public.legal_holds USING btree (case_family_id);


--
-- Name: ix_notifications_user; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_notifications_user ON public.notifications USING btree (user_id, id);


--
-- Name: ix_object_chunks_embedding_hnsw; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_chunks_embedding_hnsw ON public.object_chunks USING hnsw (embedding public.vector_cosine_ops) WITH (m='16', ef_construction='64');


--
-- Name: ix_object_chunks_search_vector; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_object_chunks_search_vector ON public.object_chunks USING gin (search_vector);


--
-- Name: ix_officer_registry_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_officer_registry_organization_id ON public.officer_registry USING btree (organization_id);


--
-- Name: ix_officer_registry_station_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_officer_registry_station_id ON public.officer_registry USING btree (station_id);


--
-- Name: ix_police_stations_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_police_stations_organization_id ON public.police_stations USING btree (organization_id);


--
-- Name: ix_report_downloads_report_export_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_downloads_report_export_id ON public.report_downloads USING btree (report_export_id);


--
-- Name: ix_report_exports_artifact_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_exports_artifact_id ON public.report_exports USING btree (artifact_id);


--
-- Name: ix_report_exports_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_exports_case_family_id ON public.report_exports USING btree (case_family_id);


--
-- Name: ix_report_exports_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_exports_sha256 ON public.report_exports USING btree (sha256);


--
-- Name: ix_report_verifications_report; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_report_verifications_report ON public.report_verifications USING btree (report_export_id, id);


--
-- Name: ix_retention_decisions_case_family_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_retention_decisions_case_family_id ON public.retention_decisions USING btree (case_family_id);


--
-- Name: ix_task_events_task_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_task_events_task_id ON public.task_events USING btree (task_id);


--
-- Name: ix_upload_chunks_upload_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_upload_chunks_upload_id ON public.upload_chunks USING btree (upload_id);


--
-- Name: ix_uploads_owner_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_uploads_owner_id ON public.uploads USING btree (owner_id);


--
-- Name: ix_user_stations_station_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_stations_station_id ON public.user_stations USING btree (station_id);


--
-- Name: ix_user_stations_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_stations_user_id ON public.user_stations USING btree (user_id);


--
-- Name: ix_users_organization_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_users_organization_id ON public.users USING btree (organization_id);


--
-- Name: uq_case_folders_name; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_case_folders_name ON public.case_folders USING btree (case_family_id, lower((name)::text));


--
-- Name: uq_case_members_one_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_case_members_one_active ON public.case_members USING btree (case_family_id, user_id) WHERE (revoked_at IS NULL);


--
-- Name: uq_case_members_one_lead; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_case_members_one_lead ON public.case_members USING btree (case_family_id) WHERE (((role)::text = 'lead'::text) AND (revoked_at IS NULL));


--
-- Name: uq_user_stations_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_user_stations_active ON public.user_stations USING btree (user_id, station_id) WHERE (revoked_at IS NULL);


--
-- Name: custody_events cdr_forbid_change_custody_events; Type: TRIGGER; Schema: cdr; Owner: -
--

CREATE TRIGGER cdr_forbid_change_custody_events BEFORE DELETE OR UPDATE ON cdr.custody_events FOR EACH ROW EXECUTE FUNCTION public.cdr_forbid_change_custody_events();


--
-- Name: records cdr_forbid_change_records; Type: TRIGGER; Schema: cdr; Owner: -
--

CREATE TRIGGER cdr_forbid_change_records BEFORE DELETE OR UPDATE ON cdr.records FOR EACH ROW EXECUTE FUNCTION public.cdr_forbid_change_records();


--
-- Name: import_batches cdr_import_batches_status_only; Type: TRIGGER; Schema: cdr; Owner: -
--

CREATE TRIGGER cdr_import_batches_status_only BEFORE UPDATE ON cdr.import_batches FOR EACH ROW EXECUTE FUNCTION public.cdr_import_batches_status_only();


--
-- Name: artifact_versions cm_artifact_versions_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_artifact_versions_permanent BEFORE DELETE OR UPDATE ON public.artifact_versions FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: artifacts cm_artifacts_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_artifacts_status_only BEFORE DELETE OR UPDATE ON public.artifacts FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('sealed', 'sealed_reason', 'sealed_by', 'sealed_at', 'status', 'withdrawn_reason', 'withdrawn_by', 'withdrawn_at');


--
-- Name: audit_checkpoints cm_audit_checkpoints_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_audit_checkpoints_permanent BEFORE DELETE OR UPDATE ON public.audit_checkpoints FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: audit_events cm_audit_events_chain; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_audit_events_chain BEFORE INSERT ON public.audit_events FOR EACH ROW EXECUTE FUNCTION public.cm_audit_chain();


--
-- Name: audit_events cm_audit_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_audit_events_permanent BEFORE DELETE OR UPDATE ON public.audit_events FOR EACH ROW EXECUTE FUNCTION public.cm_audit_chain_permanent();


--
-- Name: authorization_events cm_authorization_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_authorization_events_permanent BEFORE DELETE OR UPDATE ON public.authorization_events FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_entries cm_case_entries_in_order; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_entries_in_order BEFORE INSERT ON public.case_entries FOR EACH ROW EXECUTE FUNCTION public.cm_case_entry_is_next();


--
-- Name: case_entries cm_case_entries_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_entries_permanent BEFORE DELETE OR UPDATE ON public.case_entries FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_families cm_case_families_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_families_status_only BEFORE DELETE OR UPDATE ON public.case_families FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('workflow_status', 'official_status', 'supervisor_id', 'display_id');


--
-- Name: case_folders cm_case_folders_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_folders_permanent BEFORE DELETE OR UPDATE ON public.case_folders FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_links cm_case_links_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_links_permanent BEFORE DELETE OR UPDATE ON public.case_links FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_members cm_case_members_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_members_status_only BEFORE DELETE OR UPDATE ON public.case_members FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('revoked_by', 'revoked_at');


--
-- Name: case_messages cm_case_messages_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_messages_permanent BEFORE DELETE OR UPDATE ON public.case_messages FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_number_changes cm_case_number_changes_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_number_changes_permanent BEFORE DELETE OR UPDATE ON public.case_number_changes FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_official_references cm_case_official_references_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_official_references_permanent BEFORE DELETE OR UPDATE ON public.case_official_references FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: case_status_events cm_case_status_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_case_status_events_permanent BEFORE DELETE OR UPDATE ON public.case_status_events FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: chain_of_custody_events cm_chain_of_custody_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_chain_of_custody_events_permanent BEFORE DELETE OR UPDATE ON public.chain_of_custody_events FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: comments cm_comments_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_comments_permanent BEFORE DELETE OR UPDATE ON public.comments FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: evidence_integrity_checks cm_evidence_integrity_checks_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_evidence_integrity_checks_permanent BEFORE DELETE OR UPDATE ON public.evidence_integrity_checks FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: evidence_items cm_evidence_items_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_evidence_items_status_only BEFORE DELETE OR UPDATE ON public.evidence_items FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('sealed', 'sealed_reason', 'sealed_by', 'sealed_at', 'status', 'withdrawn_reason', 'withdrawn_by', 'withdrawn_at');


--
-- Name: evidence_objects cm_evidence_objects_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_evidence_objects_permanent BEFORE DELETE OR UPDATE ON public.evidence_objects FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: evidence_source_references cm_evidence_source_references_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_evidence_source_references_permanent BEFORE DELETE OR UPDATE ON public.evidence_source_references FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: evidence_versions cm_evidence_versions_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_evidence_versions_permanent BEFORE DELETE OR UPDATE ON public.evidence_versions FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: idempotency_keys cm_idempotency_keys_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_idempotency_keys_permanent BEFORE DELETE OR UPDATE ON public.idempotency_keys FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: integration_imports cm_integration_imports_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_integration_imports_permanent BEFORE DELETE OR UPDATE ON public.integration_imports FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: integration_indicators cm_integration_indicators_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_integration_indicators_permanent BEFORE DELETE OR UPDATE ON public.integration_indicators FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: integration_source_events cm_integration_source_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_integration_source_events_permanent BEFORE DELETE OR UPDATE ON public.integration_source_events FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: integration_sources cm_integration_sources_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_integration_sources_status_only BEFORE DELETE OR UPDATE ON public.integration_sources FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('status', 'key_hash', 'key_prefix', 'key_issued_at');


--
-- Name: investigation_tasks cm_investigation_tasks_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_investigation_tasks_status_only BEFORE DELETE OR UPDATE ON public.investigation_tasks FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('status', 'assignee_id', 'version');


--
-- Name: job_runs cm_job_runs_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_job_runs_permanent BEFORE DELETE OR UPDATE ON public.job_runs FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: legal_holds cm_legal_holds_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_legal_holds_status_only BEFORE DELETE OR UPDATE ON public.legal_holds FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('released_by', 'released_at', 'release_reason');


--
-- Name: notifications cm_notifications_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_notifications_status_only BEFORE DELETE OR UPDATE ON public.notifications FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('read_at');


--
-- Name: object_chunks cm_object_chunks_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_object_chunks_status_only BEFORE DELETE OR UPDATE ON public.object_chunks FOR EACH ROW EXECUTE FUNCTION public.cm_object_chunk_vectors_only();


--
-- Name: object_pages cm_object_pages_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_object_pages_permanent BEFORE DELETE OR UPDATE ON public.object_pages FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: object_texts cm_object_texts_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_object_texts_permanent BEFORE DELETE OR UPDATE ON public.object_texts FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: officer_registry cm_officer_registry_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_officer_registry_status_only BEFORE DELETE OR UPDATE ON public.officer_registry FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('full_name', 'rank', 'station_id', 'highest_role');


--
-- Name: organizations cm_organizations_rules; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_organizations_rules BEFORE DELETE OR UPDATE ON public.organizations FOR EACH ROW EXECUTE FUNCTION public.cm_organization_rules();


--
-- Name: police_stations cm_police_stations_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_police_stations_status_only BEFORE DELETE OR UPDATE ON public.police_stations FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('name', 'district', 'status');


--
-- Name: report_downloads cm_report_downloads_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_report_downloads_permanent BEFORE DELETE OR UPDATE ON public.report_downloads FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: report_exports cm_report_exports_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_report_exports_permanent BEFORE DELETE OR UPDATE ON public.report_exports FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: report_verifications cm_report_verifications_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_report_verifications_permanent BEFORE DELETE OR UPDATE ON public.report_verifications FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: retention_decisions cm_retention_decisions_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_retention_decisions_status_only BEFORE DELETE OR UPDATE ON public.retention_decisions FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('status', 'decided_by', 'decided_at', 'decision_note');


--
-- Name: retention_policies cm_retention_policies_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_retention_policies_status_only BEFORE DELETE OR UPDATE ON public.retention_policies FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('status');


--
-- Name: task_events cm_task_events_permanent; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_task_events_permanent BEFORE DELETE OR UPDATE ON public.task_events FOR EACH ROW EXECUTE FUNCTION public.cm_forbid_change();


--
-- Name: user_stations cm_user_stations_status_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER cm_user_stations_status_only BEFORE DELETE OR UPDATE ON public.user_stations FOR EACH ROW EXECUTE FUNCTION public.cm_status_only('revoked_by', 'revoked_at');


--
-- Name: custody_events fk_custody_events_actor_id_users; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.custody_events
    ADD CONSTRAINT fk_custody_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id) ON DELETE RESTRICT;


--
-- Name: custody_events fk_custody_events_import_batch_id_import_batches; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.custody_events
    ADD CONSTRAINT fk_custody_events_import_batch_id_import_batches FOREIGN KEY (import_batch_id) REFERENCES cdr.import_batches(id) ON DELETE RESTRICT;


--
-- Name: import_batches fk_import_batches_case_family_id_case_families; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.import_batches
    ADD CONSTRAINT fk_import_batches_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id) ON DELETE RESTRICT;


--
-- Name: import_batches fk_import_batches_uploaded_by_users; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.import_batches
    ADD CONSTRAINT fk_import_batches_uploaded_by_users FOREIGN KEY (uploaded_by) REFERENCES public.users(id) ON DELETE RESTRICT;


--
-- Name: records fk_records_case_family_id_case_families; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.records
    ADD CONSTRAINT fk_records_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id) ON DELETE RESTRICT;


--
-- Name: records fk_records_import_batch_id_import_batches; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.records
    ADD CONSTRAINT fk_records_import_batch_id_import_batches FOREIGN KEY (import_batch_id) REFERENCES cdr.import_batches(id) ON DELETE RESTRICT;


--
-- Name: validation_errors fk_validation_errors_import_batch_id_import_batches; Type: FK CONSTRAINT; Schema: cdr; Owner: -
--

ALTER TABLE ONLY cdr.validation_errors
    ADD CONSTRAINT fk_validation_errors_import_batch_id_import_batches FOREIGN KEY (import_batch_id) REFERENCES cdr.import_batches(id) ON DELETE RESTRICT;


--
-- Name: artifact_versions fk_artifact_versions_artifact_id_artifacts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifact_versions
    ADD CONSTRAINT fk_artifact_versions_artifact_id_artifacts FOREIGN KEY (artifact_id) REFERENCES public.artifacts(id);


--
-- Name: artifact_versions fk_artifact_versions_author_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifact_versions
    ADD CONSTRAINT fk_artifact_versions_author_id_users FOREIGN KEY (author_id) REFERENCES public.users(id);


--
-- Name: artifacts fk_artifacts_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT fk_artifacts_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: artifacts fk_artifacts_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT fk_artifacts_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: artifacts fk_artifacts_folder_id_case_folders; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT fk_artifacts_folder_id_case_folders FOREIGN KEY (folder_id) REFERENCES public.case_folders(id);


--
-- Name: artifacts fk_artifacts_sealed_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT fk_artifacts_sealed_by_users FOREIGN KEY (sealed_by) REFERENCES public.users(id);


--
-- Name: artifacts fk_artifacts_withdrawn_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.artifacts
    ADD CONSTRAINT fk_artifacts_withdrawn_by_users FOREIGN KEY (withdrawn_by) REFERENCES public.users(id);


--
-- Name: audit_checkpoints fk_audit_checkpoints_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_checkpoints
    ADD CONSTRAINT fk_audit_checkpoints_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: authorization_events fk_authorization_events_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.authorization_events
    ADD CONSTRAINT fk_authorization_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: authorization_events fk_authorization_events_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.authorization_events
    ADD CONSTRAINT fk_authorization_events_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: authorization_events fk_authorization_events_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.authorization_events
    ADD CONSTRAINT fk_authorization_events_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: authorization_events fk_authorization_events_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.authorization_events
    ADD CONSTRAINT fk_authorization_events_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: case_access_grants fk_case_access_grants_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access_grants
    ADD CONSTRAINT fk_case_access_grants_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: case_access_grants fk_case_access_grants_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access_grants
    ADD CONSTRAINT fk_case_access_grants_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id) ON DELETE CASCADE;


--
-- Name: case_chat_reads fk_case_chat_reads_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_chat_reads
    ADD CONSTRAINT fk_case_chat_reads_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_chat_reads fk_case_chat_reads_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_chat_reads
    ADD CONSTRAINT fk_case_chat_reads_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: case_documents fk_case_documents_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_documents
    ADD CONSTRAINT fk_case_documents_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: case_entities fk_case_entities_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entities
    ADD CONSTRAINT fk_case_entities_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: case_entities fk_case_entities_document_id_case_documents; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entities
    ADD CONSTRAINT fk_case_entities_document_id_case_documents FOREIGN KEY (document_id) REFERENCES public.case_documents(id) ON DELETE CASCADE;


--
-- Name: case_entries fk_case_entries_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entries
    ADD CONSTRAINT fk_case_entries_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: case_entries fk_case_entries_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_entries
    ADD CONSTRAINT fk_case_entries_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_events fk_case_events_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_events
    ADD CONSTRAINT fk_case_events_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: case_events fk_case_events_document_id_case_documents; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_events
    ADD CONSTRAINT fk_case_events_document_id_case_documents FOREIGN KEY (document_id) REFERENCES public.case_documents(id) ON DELETE SET NULL;


--
-- Name: case_families fk_case_families_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT fk_case_families_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: case_families fk_case_families_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT fk_case_families_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: case_families fk_case_families_station_id_police_stations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT fk_case_families_station_id_police_stations FOREIGN KEY (station_id) REFERENCES public.police_stations(id);


--
-- Name: case_families fk_case_families_supervisor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_families
    ADD CONSTRAINT fk_case_families_supervisor_id_users FOREIGN KEY (supervisor_id) REFERENCES public.users(id);


--
-- Name: case_folders fk_case_folders_added_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_folders
    ADD CONSTRAINT fk_case_folders_added_by_users FOREIGN KEY (added_by) REFERENCES public.users(id);


--
-- Name: case_folders fk_case_folders_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_folders
    ADD CONSTRAINT fk_case_folders_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_links fk_case_links_artifact_id_artifacts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_artifact_id_artifacts FOREIGN KEY (artifact_id) REFERENCES public.artifacts(id);


--
-- Name: case_links fk_case_links_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_links fk_case_links_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: case_links fk_case_links_knowledge_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_knowledge_case_id_cases FOREIGN KEY (knowledge_case_id) REFERENCES public.cases(id);


--
-- Name: case_links fk_case_links_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: case_links fk_case_links_target_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_target_family_id_case_families FOREIGN KEY (target_family_id) REFERENCES public.case_families(id);


--
-- Name: case_members fk_case_members_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_members
    ADD CONSTRAINT fk_case_members_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_members fk_case_members_granted_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_members
    ADD CONSTRAINT fk_case_members_granted_by_users FOREIGN KEY (granted_by) REFERENCES public.users(id);


--
-- Name: case_members fk_case_members_revoked_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_members
    ADD CONSTRAINT fk_case_members_revoked_by_users FOREIGN KEY (revoked_by) REFERENCES public.users(id);


--
-- Name: case_members fk_case_members_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_members
    ADD CONSTRAINT fk_case_members_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: case_messages fk_case_messages_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_messages
    ADD CONSTRAINT fk_case_messages_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_messages fk_case_messages_recipient_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_messages
    ADD CONSTRAINT fk_case_messages_recipient_id_users FOREIGN KEY (recipient_id) REFERENCES public.users(id);


--
-- Name: case_messages fk_case_messages_sender_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_messages
    ADD CONSTRAINT fk_case_messages_sender_id_users FOREIGN KEY (sender_id) REFERENCES public.users(id);


--
-- Name: case_number_changes fk_case_number_changes_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_number_changes
    ADD CONSTRAINT fk_case_number_changes_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_number_changes fk_case_number_changes_changed_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_number_changes
    ADD CONSTRAINT fk_case_number_changes_changed_by_users FOREIGN KEY (changed_by) REFERENCES public.users(id);


--
-- Name: case_number_changes fk_case_number_changes_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_number_changes
    ADD CONSTRAINT fk_case_number_changes_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: case_official_references fk_case_official_references_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_official_references
    ADD CONSTRAINT fk_case_official_references_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: case_official_references fk_case_official_references_recorded_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_official_references
    ADD CONSTRAINT fk_case_official_references_recorded_by_users FOREIGN KEY (recorded_by) REFERENCES public.users(id);


--
-- Name: case_status_events fk_case_status_events_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_status_events
    ADD CONSTRAINT fk_case_status_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: case_status_events fk_case_status_events_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_status_events
    ADD CONSTRAINT fk_case_status_events_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: cases fk_cases_last_ingestion_run_id_ingestion_runs; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cases
    ADD CONSTRAINT fk_cases_last_ingestion_run_id_ingestion_runs FOREIGN KEY (last_ingestion_run_id) REFERENCES public.ingestion_runs(id) ON DELETE SET NULL;


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_evidence_item_id_evidence_items; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_evidence_item_id_evidence_items FOREIGN KEY (evidence_item_id) REFERENCES public.evidence_items(id);


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_evidence_version_id_evidence_408d; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_evidence_version_id_evidence_408d FOREIGN KEY (evidence_version_id) REFERENCES public.evidence_versions(id);


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_from_custodian_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_from_custodian_id_users FOREIGN KEY (from_custodian_id) REFERENCES public.users(id);


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_related_event_id_chain_of_cu_d17e; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_related_event_id_chain_of_cu_d17e FOREIGN KEY (related_event_id) REFERENCES public.chain_of_custody_events(id);


--
-- Name: chain_of_custody_events fk_chain_of_custody_events_to_custodian_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.chain_of_custody_events
    ADD CONSTRAINT fk_chain_of_custody_events_to_custodian_id_users FOREIGN KEY (to_custodian_id) REFERENCES public.users(id);


--
-- Name: comments fk_comments_author_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comments
    ADD CONSTRAINT fk_comments_author_id_users FOREIGN KEY (author_id) REFERENCES public.users(id);


--
-- Name: comments fk_comments_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comments
    ADD CONSTRAINT fk_comments_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: comments fk_comments_replaces_comment_id_comments; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.comments
    ADD CONSTRAINT fk_comments_replaces_comment_id_comments FOREIGN KEY (replaces_comment_id) REFERENCES public.comments(id);


--
-- Name: document_chunks fk_document_chunks_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT fk_document_chunks_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: document_chunks fk_document_chunks_document_id_case_documents; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_chunks
    ADD CONSTRAINT fk_document_chunks_document_id_case_documents FOREIGN KEY (document_id) REFERENCES public.case_documents(id) ON DELETE CASCADE;


--
-- Name: document_pages fk_document_pages_document_id_case_documents; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_pages
    ADD CONSTRAINT fk_document_pages_document_id_case_documents FOREIGN KEY (document_id) REFERENCES public.case_documents(id) ON DELETE CASCADE;


--
-- Name: document_provisions fk_document_provisions_case_id_cases; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_provisions
    ADD CONSTRAINT fk_document_provisions_case_id_cases FOREIGN KEY (case_id) REFERENCES public.cases(id) ON DELETE CASCADE;


--
-- Name: document_provisions fk_document_provisions_document_id_case_documents; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.document_provisions
    ADD CONSTRAINT fk_document_provisions_document_id_case_documents FOREIGN KEY (document_id) REFERENCES public.case_documents(id) ON DELETE CASCADE;


--
-- Name: evidence_integrity_checks fk_evidence_integrity_checks_checked_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_integrity_checks
    ADD CONSTRAINT fk_evidence_integrity_checks_checked_by_users FOREIGN KEY (checked_by) REFERENCES public.users(id);


--
-- Name: evidence_integrity_checks fk_evidence_integrity_checks_evidence_item_id_evidence_items; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_integrity_checks
    ADD CONSTRAINT fk_evidence_integrity_checks_evidence_item_id_evidence_items FOREIGN KEY (evidence_item_id) REFERENCES public.evidence_items(id);


--
-- Name: evidence_integrity_checks fk_evidence_integrity_checks_object_sha256_evidence_objects; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_integrity_checks
    ADD CONSTRAINT fk_evidence_integrity_checks_object_sha256_evidence_objects FOREIGN KEY (object_sha256) REFERENCES public.evidence_objects(sha256);


--
-- Name: evidence_items fk_evidence_items_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT fk_evidence_items_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: evidence_items fk_evidence_items_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT fk_evidence_items_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: evidence_items fk_evidence_items_folder_id_case_folders; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT fk_evidence_items_folder_id_case_folders FOREIGN KEY (folder_id) REFERENCES public.case_folders(id);


--
-- Name: evidence_items fk_evidence_items_sealed_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT fk_evidence_items_sealed_by_users FOREIGN KEY (sealed_by) REFERENCES public.users(id);


--
-- Name: evidence_items fk_evidence_items_withdrawn_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_items
    ADD CONSTRAINT fk_evidence_items_withdrawn_by_users FOREIGN KEY (withdrawn_by) REFERENCES public.users(id);


--
-- Name: evidence_source_references fk_evidence_source_references_evidence_version_id_evide_f2c9; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_source_references
    ADD CONSTRAINT fk_evidence_source_references_evidence_version_id_evide_f2c9 FOREIGN KEY (evidence_version_id) REFERENCES public.evidence_versions(id);


--
-- Name: evidence_source_references fk_evidence_source_references_imported_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_source_references
    ADD CONSTRAINT fk_evidence_source_references_imported_by_users FOREIGN KEY (imported_by) REFERENCES public.users(id);


--
-- Name: evidence_versions fk_evidence_versions_evidence_item_id_evidence_items; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_versions
    ADD CONSTRAINT fk_evidence_versions_evidence_item_id_evidence_items FOREIGN KEY (evidence_item_id) REFERENCES public.evidence_items(id);


--
-- Name: evidence_versions fk_evidence_versions_object_sha256_evidence_objects; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_versions
    ADD CONSTRAINT fk_evidence_versions_object_sha256_evidence_objects FOREIGN KEY (object_sha256) REFERENCES public.evidence_objects(sha256);


--
-- Name: evidence_versions fk_evidence_versions_uploaded_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.evidence_versions
    ADD CONSTRAINT fk_evidence_versions_uploaded_by_users FOREIGN KEY (uploaded_by) REFERENCES public.users(id);


--
-- Name: idempotency_keys fk_idempotency_keys_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.idempotency_keys
    ADD CONSTRAINT fk_idempotency_keys_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: integration_imports fk_integration_imports_artifact_id_artifacts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_artifact_id_artifacts FOREIGN KEY (artifact_id) REFERENCES public.artifacts(id);


--
-- Name: integration_imports fk_integration_imports_artifact_version_id_artifact_versions; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_artifact_version_id_artifact_versions FOREIGN KEY (artifact_version_id) REFERENCES public.artifact_versions(id);


--
-- Name: integration_imports fk_integration_imports_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: integration_imports fk_integration_imports_imported_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_imported_by_users FOREIGN KEY (imported_by) REFERENCES public.users(id);


--
-- Name: integration_imports fk_integration_imports_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: integration_imports fk_integration_imports_source_id_integration_sources; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_imports
    ADD CONSTRAINT fk_integration_imports_source_id_integration_sources FOREIGN KEY (source_id) REFERENCES public.integration_sources(id);


--
-- Name: integration_indicators fk_integration_indicators_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_indicators
    ADD CONSTRAINT fk_integration_indicators_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: integration_indicators fk_integration_indicators_import_id_integration_imports; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_indicators
    ADD CONSTRAINT fk_integration_indicators_import_id_integration_imports FOREIGN KEY (import_id) REFERENCES public.integration_imports(id);


--
-- Name: integration_indicators fk_integration_indicators_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_indicators
    ADD CONSTRAINT fk_integration_indicators_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: integration_source_events fk_integration_source_events_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_source_events
    ADD CONSTRAINT fk_integration_source_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: integration_source_events fk_integration_source_events_source_id_integration_sources; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_source_events
    ADD CONSTRAINT fk_integration_source_events_source_id_integration_sources FOREIGN KEY (source_id) REFERENCES public.integration_sources(id);


--
-- Name: integration_sources fk_integration_sources_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_sources
    ADD CONSTRAINT fk_integration_sources_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: integration_sources fk_integration_sources_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.integration_sources
    ADD CONSTRAINT fk_integration_sources_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: investigation_tasks fk_investigation_tasks_assignee_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.investigation_tasks
    ADD CONSTRAINT fk_investigation_tasks_assignee_id_users FOREIGN KEY (assignee_id) REFERENCES public.users(id);


--
-- Name: investigation_tasks fk_investigation_tasks_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.investigation_tasks
    ADD CONSTRAINT fk_investigation_tasks_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: investigation_tasks fk_investigation_tasks_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.investigation_tasks
    ADD CONSTRAINT fk_investigation_tasks_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: job_runs fk_job_runs_started_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.job_runs
    ADD CONSTRAINT fk_job_runs_started_by_users FOREIGN KEY (started_by) REFERENCES public.users(id);


--
-- Name: legal_holds fk_legal_holds_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legal_holds
    ADD CONSTRAINT fk_legal_holds_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: legal_holds fk_legal_holds_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legal_holds
    ADD CONSTRAINT fk_legal_holds_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: legal_holds fk_legal_holds_placed_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legal_holds
    ADD CONSTRAINT fk_legal_holds_placed_by_users FOREIGN KEY (placed_by) REFERENCES public.users(id);


--
-- Name: legal_holds fk_legal_holds_released_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.legal_holds
    ADD CONSTRAINT fk_legal_holds_released_by_users FOREIGN KEY (released_by) REFERENCES public.users(id);


--
-- Name: notifications fk_notifications_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT fk_notifications_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: notifications fk_notifications_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.notifications
    ADD CONSTRAINT fk_notifications_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: object_chunks fk_object_chunks_source_kind_object_texts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_chunks
    ADD CONSTRAINT fk_object_chunks_source_kind_object_texts FOREIGN KEY (source_kind, sha256) REFERENCES public.object_texts(source_kind, sha256);


--
-- Name: object_pages fk_object_pages_source_kind_object_texts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.object_pages
    ADD CONSTRAINT fk_object_pages_source_kind_object_texts FOREIGN KEY (source_kind, sha256) REFERENCES public.object_texts(source_kind, sha256);


--
-- Name: officer_registry fk_officer_registry_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.officer_registry
    ADD CONSTRAINT fk_officer_registry_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: officer_registry fk_officer_registry_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.officer_registry
    ADD CONSTRAINT fk_officer_registry_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: officer_registry fk_officer_registry_station_id_police_stations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.officer_registry
    ADD CONSTRAINT fk_officer_registry_station_id_police_stations FOREIGN KEY (station_id) REFERENCES public.police_stations(id);


--
-- Name: police_stations fk_police_stations_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.police_stations
    ADD CONSTRAINT fk_police_stations_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: police_stations fk_police_stations_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.police_stations
    ADD CONSTRAINT fk_police_stations_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: report_downloads fk_report_downloads_downloaded_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_downloads
    ADD CONSTRAINT fk_report_downloads_downloaded_by_users FOREIGN KEY (downloaded_by) REFERENCES public.users(id);


--
-- Name: report_downloads fk_report_downloads_report_export_id_report_exports; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_downloads
    ADD CONSTRAINT fk_report_downloads_report_export_id_report_exports FOREIGN KEY (report_export_id) REFERENCES public.report_exports(id);


--
-- Name: report_exports fk_report_exports_artifact_id_artifacts; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT fk_report_exports_artifact_id_artifacts FOREIGN KEY (artifact_id) REFERENCES public.artifacts(id);


--
-- Name: report_exports fk_report_exports_artifact_version_id_artifact_versions; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT fk_report_exports_artifact_version_id_artifact_versions FOREIGN KEY (artifact_version_id) REFERENCES public.artifact_versions(id);


--
-- Name: report_exports fk_report_exports_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT fk_report_exports_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: report_exports fk_report_exports_generated_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT fk_report_exports_generated_by_users FOREIGN KEY (generated_by) REFERENCES public.users(id);


--
-- Name: report_exports fk_report_exports_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_exports
    ADD CONSTRAINT fk_report_exports_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: report_verifications fk_report_verifications_checked_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_verifications
    ADD CONSTRAINT fk_report_verifications_checked_by_users FOREIGN KEY (checked_by) REFERENCES public.users(id);


--
-- Name: report_verifications fk_report_verifications_report_export_id_report_exports; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.report_verifications
    ADD CONSTRAINT fk_report_verifications_report_export_id_report_exports FOREIGN KEY (report_export_id) REFERENCES public.report_exports(id);


--
-- Name: retention_decisions fk_retention_decisions_case_family_id_case_families; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT fk_retention_decisions_case_family_id_case_families FOREIGN KEY (case_family_id) REFERENCES public.case_families(id);


--
-- Name: retention_decisions fk_retention_decisions_decided_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT fk_retention_decisions_decided_by_users FOREIGN KEY (decided_by) REFERENCES public.users(id);


--
-- Name: retention_decisions fk_retention_decisions_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT fk_retention_decisions_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: retention_decisions fk_retention_decisions_policy_id_retention_policies; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT fk_retention_decisions_policy_id_retention_policies FOREIGN KEY (policy_id) REFERENCES public.retention_policies(id);


--
-- Name: retention_decisions fk_retention_decisions_proposed_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_decisions
    ADD CONSTRAINT fk_retention_decisions_proposed_by_users FOREIGN KEY (proposed_by) REFERENCES public.users(id);


--
-- Name: retention_policies fk_retention_policies_created_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_policies
    ADD CONSTRAINT fk_retention_policies_created_by_users FOREIGN KEY (created_by) REFERENCES public.users(id);


--
-- Name: retention_policies fk_retention_policies_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.retention_policies
    ADD CONSTRAINT fk_retention_policies_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- Name: task_events fk_task_events_actor_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_events
    ADD CONSTRAINT fk_task_events_actor_id_users FOREIGN KEY (actor_id) REFERENCES public.users(id);


--
-- Name: task_events fk_task_events_task_id_investigation_tasks; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.task_events
    ADD CONSTRAINT fk_task_events_task_id_investigation_tasks FOREIGN KEY (task_id) REFERENCES public.investigation_tasks(id);


--
-- Name: upload_chunks fk_upload_chunks_upload_id_uploads; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.upload_chunks
    ADD CONSTRAINT fk_upload_chunks_upload_id_uploads FOREIGN KEY (upload_id) REFERENCES public.uploads(id) ON DELETE CASCADE;


--
-- Name: user_mfa fk_user_mfa_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_mfa
    ADD CONSTRAINT fk_user_mfa_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: user_stations fk_user_stations_assigned_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_stations
    ADD CONSTRAINT fk_user_stations_assigned_by_users FOREIGN KEY (assigned_by) REFERENCES public.users(id);


--
-- Name: user_stations fk_user_stations_revoked_by_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_stations
    ADD CONSTRAINT fk_user_stations_revoked_by_users FOREIGN KEY (revoked_by) REFERENCES public.users(id);


--
-- Name: user_stations fk_user_stations_station_id_police_stations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_stations
    ADD CONSTRAINT fk_user_stations_station_id_police_stations FOREIGN KEY (station_id) REFERENCES public.police_stations(id);


--
-- Name: user_stations fk_user_stations_user_id_users; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_stations
    ADD CONSTRAINT fk_user_stations_user_id_users FOREIGN KEY (user_id) REFERENCES public.users(id);


--
-- Name: users fk_users_officer_id_officer_registry; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT fk_users_officer_id_officer_registry FOREIGN KEY (officer_id) REFERENCES public.officer_registry(id);


--
-- Name: users fk_users_organization_id_organizations; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.users
    ADD CONSTRAINT fk_users_organization_id_organizations FOREIGN KEY (organization_id) REFERENCES public.organizations(id);


--
-- PostgreSQL database dump complete
--


