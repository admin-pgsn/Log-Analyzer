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
-- Name: btree_gist; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA public;


--
-- Name: EXTENSION btree_gist; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION btree_gist IS 'support for indexing common datatypes in GiST';


--
-- Name: pg_trgm; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA public;


--
-- Name: EXTENSION pg_trgm; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION pg_trgm IS 'text similarity measurement and index searching based on trigrams';


--
-- Name: ipdr_delete_batch(uuid, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_delete_batch(p_batch uuid, p_by text, p_reason text) RETURNS jsonb
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $_$
DECLARE
    b record;
    n bigint;
    counts jsonb := '{}'::jsonb;
    t text;
BEGIN
    IF p_by IS NULL OR btrim(p_by) = '' OR p_reason IS NULL OR length(btrim(p_reason)) < 5 THEN
        RAISE EXCEPTION 'deleting a batch needs the user and a reason of at least 5 characters'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT id, status INTO b FROM ingest_batches WHERE id = p_batch FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no ingest batch %', p_batch USING ERRCODE = 'no_data_found';
    END IF;
    IF b.status NOT IN ('completed', 'failed') THEN
        RAISE EXCEPTION 'ingest batch % is %; only a completed or failed batch can be deleted', p_batch, b.status
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- Subjects whose anomaly detections may lose their evidence (anomaly subjects: msisdn | imsi | subscriber_ip).
    DROP TABLE IF EXISTS ipdr_deleted_subjects;
    CREATE TEMP TABLE ipdr_deleted_subjects (subject_type text, subject_value text) ON COMMIT DROP;
    INSERT INTO ipdr_deleted_subjects
        SELECT DISTINCT 'msisdn', msisdn FROM ipdr_flow WHERE ingest_batch_id = p_batch AND msisdn IS NOT NULL
        UNION SELECT DISTINCT 'msisdn', msisdn FROM aaa_session WHERE ingest_batch_id = p_batch AND msisdn IS NOT NULL
        UNION SELECT DISTINCT 'imsi', imsi FROM ipdr_flow WHERE ingest_batch_id = p_batch AND imsi IS NOT NULL
        UNION SELECT DISTINCT 'imsi', imsi FROM aaa_session WHERE ingest_batch_id = p_batch AND imsi IS NOT NULL
        UNION SELECT DISTINCT 'subscriber_ip', host(subscriber_ip) FROM ipdr_flow
              WHERE ingest_batch_id = p_batch AND subscriber_ip IS NOT NULL;

    DELETE FROM ti_match m USING ipdr_flow f
     WHERE f.ingest_batch_id = p_batch AND m.event_id = f.event_id AND m.session_start = f.session_start;
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('ti_match', n);

    FOREACH t IN ARRAY ARRAY['ipdr_flow', 'nat_translation', 'aaa_session', 'cdr_record', 'subscriber_profile',
                             'cell_site', 'device_artefact', 'flow_template'] LOOP
        EXECUTE format('DELETE FROM public.%I WHERE ingest_batch_id = $1', t) USING p_batch;
        GET DIAGNOSTICS n = ROW_COUNT;
        counts := counts || jsonb_build_object(t, n);
    END LOOP;
    DELETE FROM ingest_rejects WHERE batch_id = p_batch;
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('ingest_rejects', n);

    DELETE FROM anomaly a USING ipdr_deleted_subjects s
     WHERE a.subject_type = s.subject_type AND a.subject_value = s.subject_value
       AND NOT (CASE s.subject_type
           WHEN 'msisdn' THEN EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.msisdn = s.subject_value)
                           OR EXISTS (SELECT 1 FROM aaa_session x WHERE x.msisdn = s.subject_value)
           WHEN 'imsi' THEN EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.imsi = s.subject_value)
                         OR EXISTS (SELECT 1 FROM aaa_session x WHERE x.imsi = s.subject_value)
           ELSE EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.subscriber_ip = s.subject_value::inet)
       END);
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('anomaly', n);

    UPDATE ingest_batches SET status = 'deleted', deleted_at = now(), deleted_by = left(btrim(p_by), 200),
                              delete_reason = left(btrim(p_reason), 500)
     WHERE id = p_batch;
    RETURN counts;
END
$_$;


--
-- Name: ipdr_delete_export(uuid, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_delete_export(p_export uuid, p_by text, p_reason text) RETURNS void
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF p_by IS NULL OR btrim(p_by) = '' OR p_reason IS NULL OR length(btrim(p_reason)) < 5 THEN
        RAISE EXCEPTION 'deleting an export needs the user and a reason of at least 5 characters'
            USING ERRCODE = 'check_violation';
    END IF;
    UPDATE exports SET deleted_at = clock_timestamp(), deleted_by = left(p_by, 64), delete_reason = left(btrim(p_reason), 500)
     WHERE id = p_export AND deleted_at IS NULL;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'export % does not exist or is already deleted', p_export USING ERRCODE = 'no_data_found';
    END IF;
END $$;


--
-- Name: ipdr_ensure_flow_partition(date); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_ensure_flow_partition(p_day date) RETURNS text
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'public', 'pg_temp'
    AS $$
        DECLARE
            part_name text;
            lo timestamptz;
            hi timestamptz;
            cols text;
        BEGIN
            IF p_day IS NULL THEN
                RAISE EXCEPTION 'p_day must not be null' USING ERRCODE = 'null_value_not_allowed';
            END IF;
            part_name := 'ipdr_flow_p' || to_char(p_day, 'YYYYMMDD');
            lo := p_day::timestamp AT TIME ZONE 'UTC';
            hi := (p_day + 1)::timestamp AT TIME ZONE 'UTC';

            PERFORM pg_advisory_xact_lock(hashtext('ipdr_flow_partition'));
            IF to_regclass('public.' || part_name) IS NOT NULL THEN
                RETURN part_name;
            END IF;

            IF NOT EXISTS (SELECT 1 FROM ipdr_flow_default WHERE session_start >= lo AND session_start < hi) THEN
                EXECUTE format('CREATE TABLE public.%I PARTITION OF public.ipdr_flow FOR VALUES FROM (%L) TO (%L)',
                               part_name, lo, hi);
                RETURN part_name;
            END IF;

            -- Slow path: move that day's rows out of DEFAULT, then attach the filled table.
            SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO cols
            FROM pg_attribute
            WHERE attrelid = 'public.ipdr_flow'::regclass AND attnum > 0 AND NOT attisdropped AND attgenerated = '';

            EXECUTE format('CREATE TABLE public.%I (LIKE public.ipdr_flow INCLUDING ALL)', part_name);

            -- PostgreSQL checks an FK that references a partitioned table against the physical
            -- partition, so rows referenced from ti_match cannot leave DEFAULT while referenced.
            -- Park those matches, move the flows, attach, then restore the matches unchanged
            -- (same id, matched_at, mode). Any future table referencing ipdr_flow must be
            -- handled here in the same way. (ti_match exists from revision 0005 onwards.)
            IF to_regclass('public.ti_match') IS NOT NULL THEN
                CREATE TEMP TABLE ipdr_parked_ti_match ON COMMIT DROP AS
                    SELECT * FROM public.ti_match WHERE session_start >= lo AND session_start < hi;
                DELETE FROM public.ti_match m USING ipdr_parked_ti_match p WHERE m.id = p.id;
            END IF;

            EXECUTE format(
                'WITH moved AS (DELETE FROM public.ipdr_flow_default WHERE session_start >= %L AND session_start < %L '
                'RETURNING %s) INSERT INTO public.%I (%s) SELECT %s FROM moved',
                lo, hi, cols, part_name, cols, cols);
            EXECUTE format('ALTER TABLE public.ipdr_flow ATTACH PARTITION public.%I FOR VALUES FROM (%L) TO (%L)',
                           part_name, lo, hi);

            IF to_regclass('public.ti_match') IS NOT NULL THEN
                INSERT INTO public.ti_match SELECT * FROM ipdr_parked_ti_match;
                DROP TABLE ipdr_parked_ti_match;
            END IF;
            RETURN part_name;
        END
        $$;


--
-- Name: ipdr_exports_guard(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_exports_guard() RETURNS trigger
    LANGUAGE plpgsql
    SET search_path TO 'public', 'pg_temp'
    AS $$
BEGIN
    IF OLD.deleted_at IS NULL AND NEW.deleted_at IS NOT NULL
       AND (to_jsonb(NEW) - 'deleted_at' - 'deleted_by' - 'delete_reason')
         = (to_jsonb(OLD) - 'deleted_at' - 'deleted_by' - 'delete_reason') THEN
        RETURN NEW;
    END IF;
    RAISE EXCEPTION 'export records are append-only (only a deletion with a reason is allowed)'
        USING ERRCODE = 'restrict_violation';
END $$;


--
-- Name: ipdr_identity_flags(text, text, text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_identity_flags(msisdn text, imsi text, imei text) RETURNS text[]
    LANGUAGE sql IMMUTABLE PARALLEL SAFE
    AS $_$
    SELECT array_remove(ARRAY[
        CASE WHEN msisdn IS NOT NULL AND msisdn !~ '^91[6-9][0-9]{9}$' AND msisdn !~ '^91[0-9]{13}$'
             THEN 'non_indian_msisdn' END,
        CASE WHEN msisdn ~ '^91[0-9]{13}$' THEN 'm2m_msisdn' END,
        CASE WHEN imsi IS NOT NULL AND left(imsi, 3) NOT IN ('404', '405') THEN 'inbound_roamer' END,
        CASE WHEN imei IS NOT NULL AND length(imei) = 15 AND NOT ipdr_luhn_ok(imei) THEN 'imei_luhn_fail' END
    ]::text[], NULL)
$_$;


--
-- Name: FUNCTION ipdr_identity_flags(msisdn text, imsi text, imei text); Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON FUNCTION public.ipdr_identity_flags(msisdn text, imsi text, imei text) IS 'India identity quality flags (SEC-D1); mirrors app.ingest.identity.identity_flags';


--
-- Name: ipdr_ingest_batches_guard(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_ingest_batches_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    is_retry boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'DELETE on table ingest_batches is not allowed: custody records are permanent'
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF OLD.status = 'deleted' THEN
        RAISE EXCEPTION 'ingest batch % is deleted, and can no longer change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status = 'deleted' THEN
        IF OLD.status NOT IN ('completed', 'failed') THEN
            RAISE EXCEPTION 'ingest batch % is %; only a completed or failed batch can be deleted', OLD.id, OLD.status
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF 
               NEW.id IS DISTINCT FROM OLD.id
               OR NEW.operator_id IS DISTINCT FROM OLD.operator_id
               OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
               OR NEW.data_kind IS DISTINCT FROM OLD.data_kind
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
               OR NEW.file_size_bytes IS DISTINCT FROM OLD.file_size_bytes
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.legal_ref IS DISTINCT FROM OLD.legal_ref
               OR NEW.received_by IS DISTINCT FROM OLD.received_by
               OR NEW.received_at IS DISTINCT FROM OLD.received_at
               OR NEW.transport IS DISTINCT FROM OLD.transport
               OR NEW.storage_path IS DISTINCT FROM OLD.storage_path
               OR NEW.created_at IS DISTINCT FROM OLD.created_at
               OR 
               NEW.parser_name IS DISTINCT FROM OLD.parser_name
               OR NEW.parser_version IS DISTINCT FROM OLD.parser_version
               OR NEW.attempt IS DISTINCT FROM OLD.attempt
               OR NEW.records_received IS DISTINCT FROM OLD.records_received
               OR NEW.records_parsed IS DISTINCT FROM OLD.records_parsed
               OR NEW.records_rejected IS DISTINCT FROM OLD.records_rejected
               OR NEW.error_detail IS DISTINCT FROM OLD.error_detail
               OR NEW.started_at IS DISTINCT FROM OLD.started_at
               OR NEW.completed_at IS DISTINCT FROM OLD.completed_at THEN
            RAISE EXCEPTION 'deleting ingest batch % may only set the deletion fields', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM ipdr_flow WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM nat_translation WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM aaa_session WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM cdr_record WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM subscriber_profile WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM cell_site WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM device_artefact WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM flow_template WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM ingest_rejects WHERE batch_id = OLD.id) THEN
            RAISE EXCEPTION 'ingest batch % still has records; delete it with ipdr_delete_batch()', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION 'ingest batch % is completed, and can no longer change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF 
               NEW.id IS DISTINCT FROM OLD.id
               OR NEW.operator_id IS DISTINCT FROM OLD.operator_id
               OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
               OR NEW.data_kind IS DISTINCT FROM OLD.data_kind
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
               OR NEW.file_size_bytes IS DISTINCT FROM OLD.file_size_bytes
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.legal_ref IS DISTINCT FROM OLD.legal_ref
               OR NEW.received_by IS DISTINCT FROM OLD.received_by
               OR NEW.received_at IS DISTINCT FROM OLD.received_at
               OR NEW.transport IS DISTINCT FROM OLD.transport
               OR NEW.storage_path IS DISTINCT FROM OLD.storage_path
               OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'custody fields of ingest batch % are immutable', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    is_retry := OLD.status = 'failed' AND NEW.status = 'parsing';
    IF OLD.status = 'failed' AND NOT is_retry THEN
        RAISE EXCEPTION 'ingest batch % is failed; it can only be retried (failed -> parsing)', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt + 1 THEN
        RAISE EXCEPTION 'retry of ingest batch % must increase attempt from % to %', OLD.id, OLD.attempt, OLD.attempt + 1
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt THEN
        RAISE EXCEPTION 'attempt of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND (
           (OLD.parser_name IS NOT NULL AND NEW.parser_name IS DISTINCT FROM OLD.parser_name)
        OR (OLD.parser_version IS NOT NULL AND NEW.parser_version IS DISTINCT FROM OLD.parser_version)) THEN
        RAISE EXCEPTION 'parser identity of ingest batch % is already set', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'received' AND NEW.status IN ('parsing', 'failed'))
        OR (OLD.status = 'parsing' AND NEW.status IN ('completed', 'failed'))
        OR is_retry) THEN
        RAISE EXCEPTION 'ingest batch status cannot change from % to %', OLD.status, NEW.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$;


--
-- Name: ipdr_luhn_ok(text); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_luhn_ok(digits text) RETURNS boolean
    LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE
    AS $_$
    SELECT digits ~ '^[0-9]{2,}$' AND (
        SELECT sum(CASE WHEN (n - 1) % 2 = 1
                        THEN (d * 2) - CASE WHEN d * 2 > 9 THEN 9 ELSE 0 END
                        ELSE d END) % 10 = 0
        FROM (SELECT ord AS n, substr(reverse(digits), ord::int, 1)::int AS d
              FROM generate_series(1, length(digits)) AS ord) AS x)
$_$;


--
-- Name: ipdr_reject_modification(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_reject_modification() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            RAISE EXCEPTION '% on table % is not allowed: %', TG_OP, TG_TABLE_NAME, TG_ARGV[0]
                USING ERRCODE = 'restrict_violation';
        END
        $$;


--
-- Name: ipdr_ti_indicator_guard(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_ti_indicator_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'DELETE on table ti_indicator is not allowed: indicator versions are permanent'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (to_jsonb(NEW) - 'valid_to') IS DISTINCT FROM (to_jsonb(OLD) - 'valid_to') THEN
                RAISE EXCEPTION 'indicator % is immutable except for closing it (valid_to)', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.valid_to IS NOT NULL AND NEW.valid_to IS DISTINCT FROM OLD.valid_to THEN
                RAISE EXCEPTION 'indicator % is already closed', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$;


--
-- Name: ipdr_unmask_grants_guard(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.ipdr_unmask_grants_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'DELETE on table unmask_grants is not allowed: grants are part of the audit record'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.case_id IS DISTINCT FROM OLD.case_id OR NEW.justification IS DISTINCT FROM OLD.justification
               OR NEW.requested_at IS DISTINCT FROM OLD.requested_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
                RAISE EXCEPTION 'unmask grant % is immutable except approval and revocation', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.approved_by IS NOT NULL AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by
                                                OR NEW.approved_at IS DISTINCT FROM OLD.approved_at) THEN
                RAISE EXCEPTION 'unmask grant % is already approved', OLD.id USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.revoked_by IS NOT NULL AND (NEW.revoked_by IS DISTINCT FROM OLD.revoked_by
                                               OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
                                               OR NEW.approved_by IS DISTINCT FROM OLD.approved_by) THEN
                RAISE EXCEPTION 'unmask grant % is revoked', OLD.id USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: aaa_session; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.aaa_session (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    realm character varying(100),
    framed_ip inet NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    session_id character varying(128) NOT NULL,
    nas_ip inet,
    acct_start timestamp with time zone NOT NULL,
    acct_stop timestamp with time zone,
    last_interim timestamp with time zone,
    rat_type character varying(16),
    cell_id character varying(64),
    session_period tstzrange GENERATED ALWAYS AS (
CASE
    WHEN ((acct_stop IS NULL) OR (acct_stop >= acct_start)) THEN tstzrange(acct_start, acct_stop, '[]'::text)
    ELSE NULL::tstzrange
END) STORED,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_aaa_session_acct_order CHECK (((acct_stop IS NULL) OR (acct_stop >= acct_start))),
    CONSTRAINT ck_aaa_session_has_identity CHECK (((msisdn IS NOT NULL) OR (imsi IS NOT NULL))),
    CONSTRAINT ck_aaa_session_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_aaa_session_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_aaa_session_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_aaa_session_interim_after_start CHECK (((last_interim IS NULL) OR (last_interim >= acct_start))),
    CONSTRAINT ck_aaa_session_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text)))
);


--
-- Name: COLUMN aaa_session.msisdn; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.aaa_session.msisdn IS 'E.164 digits without plus sign, e.g. 919876543210; non-Indian numbers are kept and flagged';


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: anomaly; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.anomaly (
    id bigint NOT NULL,
    detector character varying(32) NOT NULL,
    model_version character varying(32) NOT NULL,
    subject_type character varying(16) NOT NULL,
    subject_value character varying(64) NOT NULL,
    operator_id smallint,
    window_start timestamp with time zone NOT NULL,
    window_end timestamp with time zone NOT NULL,
    feature character varying(64) NOT NULL,
    baseline_median double precision,
    baseline_mad double precision,
    observed double precision NOT NULL,
    robust_z double precision,
    score double precision NOT NULL,
    explanation text NOT NULL,
    status character varying(16) DEFAULT 'new'::character varying NOT NULL,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    run_id bigint,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    triaged_by bigint,
    triaged_at timestamp with time zone,
    triage_note text,
    CONSTRAINT ck_anomaly_details_object CHECK ((jsonb_typeof(details) = 'object'::text)),
    CONSTRAINT ck_anomaly_detector CHECK (((detector)::text = ANY ((ARRAY['volume_spike'::character varying, 'exfil_ratio'::character varying, 'fan_out'::character varying, 'new_country'::character varying, 'new_asn'::character varying, 'night_shift'::character varying, 'beaconing'::character varying, 'tor_vpn_onset'::character varying])::text[]))),
    CONSTRAINT ck_anomaly_explanation_present CHECK ((length(explanation) > 0)),
    CONSTRAINT ck_anomaly_mad_nonneg CHECK (((baseline_mad IS NULL) OR (baseline_mad >= (0)::double precision))),
    CONSTRAINT ck_anomaly_score_range CHECK (((score >= (0)::double precision) AND (score <= (100)::double precision))),
    CONSTRAINT ck_anomaly_status CHECK (((status)::text = ANY ((ARRAY['new'::character varying, 'acknowledged'::character varying, 'dismissed'::character varying, 'escalated'::character varying])::text[]))),
    CONSTRAINT ck_anomaly_subject_type CHECK (((subject_type)::text = ANY ((ARRAY['msisdn'::character varying, 'subscriber_ip'::character varying, 'imsi'::character varying])::text[]))),
    CONSTRAINT ck_anomaly_triage_pair CHECK (((triaged_by IS NULL) = (triaged_at IS NULL))),
    CONSTRAINT ck_anomaly_window_order CHECK ((window_end > window_start))
);


--
-- Name: anomaly_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.anomaly ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.anomaly_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: anomaly_run; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.anomaly_run (
    id bigint NOT NULL,
    model_version character varying(32) NOT NULL,
    time_from timestamp with time zone NOT NULL,
    time_to timestamp with time zone NOT NULL,
    detectors character varying(32)[] NOT NULL,
    parameters jsonb DEFAULT '{}'::jsonb NOT NULL,
    started_by character varying(64) NOT NULL,
    started_at timestamp with time zone NOT NULL,
    finished_at timestamp with time zone DEFAULT now() NOT NULL,
    detections integer DEFAULT 0 NOT NULL,
    inserted integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_anomaly_run_counts CHECK (((detections >= 0) AND (inserted >= 0) AND (inserted <= detections))),
    CONSTRAINT ck_anomaly_run_finish_order CHECK ((finished_at >= started_at)),
    CONSTRAINT ck_anomaly_run_parameters_object CHECK ((jsonb_typeof(parameters) = 'object'::text)),
    CONSTRAINT ck_anomaly_run_range_order CHECK ((time_to > time_from))
);


--
-- Name: anomaly_run_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.anomaly_run ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.anomaly_run_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: app_role; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_role (
    id smallint NOT NULL,
    code character varying(32) NOT NULL,
    description text NOT NULL,
    CONSTRAINT ck_app_role_code_known CHECK (((code)::text = ANY ((ARRAY['viewer'::character varying, 'analyst'::character varying, 'investigator'::character varying, 'supervisor'::character varying, 'admin'::character varying, 'auditor'::character varying, 'ipdr_user'::character varying])::text[])))
);


--
-- Name: app_role_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.app_role ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.app_role_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: app_user; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.app_user (
    id bigint NOT NULL,
    username character varying(64) NOT NULL,
    full_name character varying(200) NOT NULL,
    password_hash text NOT NULL,
    is_active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    last_login_at timestamp with time zone,
    failed_logins smallint DEFAULT 0 NOT NULL,
    locked_until timestamp with time zone,
    password_changed_at timestamp with time zone DEFAULT now() NOT NULL,
    mfa_secret text,
    mfa_pending_secret text,
    mfa_enabled_at timestamp with time zone,
    mfa_last_step bigint,
    CONSTRAINT ck_app_user_failed_logins_range CHECK (((failed_logins >= 0) AND (failed_logins <= 100))),
    CONSTRAINT ck_app_user_mfa_secret_iff_enabled CHECK (((mfa_secret IS NULL) = (mfa_enabled_at IS NULL))),
    CONSTRAINT ck_app_user_password_hash_argon2id CHECK ((password_hash ~~ '$argon2id$%'::text)),
    CONSTRAINT ck_app_user_username_format CHECK (((username)::text ~ '^[a-z0-9._-]{3,64}$'::text))
);


--
-- Name: app_user_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.app_user ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.app_user_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: audit_ledger; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_ledger (
    seq bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    actor_user_id bigint,
    actor_username character varying(64) NOT NULL,
    action character varying(64) NOT NULL,
    target_type character varying(64),
    target_ref character varying(256),
    case_ref character varying(128),
    justification text,
    client_ip inet,
    outcome character varying(16) NOT NULL,
    details jsonb DEFAULT '{}'::jsonb NOT NULL,
    prev_hash character varying(64) NOT NULL,
    hash character varying(64) NOT NULL,
    CONSTRAINT ck_audit_ledger_action_format CHECK (((action)::text ~ '^[a-z][a-z0-9_.]{0,63}$'::text)),
    CONSTRAINT ck_audit_ledger_details_object CHECK ((jsonb_typeof(details) = 'object'::text)),
    CONSTRAINT ck_audit_ledger_hash_differs CHECK (((hash)::text <> (prev_hash)::text)),
    CONSTRAINT ck_audit_ledger_hash_format CHECK (((hash)::text ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_audit_ledger_outcome CHECK (((outcome)::text = ANY ((ARRAY['success'::character varying, 'denied'::character varying, 'error'::character varying])::text[]))),
    CONSTRAINT ck_audit_ledger_prev_hash_format CHECK (((prev_hash)::text ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: audit_ledger_seq_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.audit_ledger ALTER COLUMN seq ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME public.audit_ledger_seq_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: case_links; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_links (
    id bigint NOT NULL,
    case_ref character varying(128) NOT NULL,
    title character varying(300) NOT NULL,
    status character varying(8) DEFAULT 'open'::character varying NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    closed_by bigint,
    closed_at timestamp with time zone,
    CONSTRAINT ck_case_links_case_ref_format CHECK (((case_ref)::text ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{2,127}$'::text)),
    CONSTRAINT ck_case_links_closed_consistent CHECK ((((status)::text = 'closed'::text) = ((closed_at IS NOT NULL) AND (closed_by IS NOT NULL)))),
    CONSTRAINT ck_case_links_status CHECK (((status)::text = ANY ((ARRAY['open'::character varying, 'closed'::character varying])::text[]))),
    CONSTRAINT ck_case_links_title_present CHECK ((length(TRIM(BOTH FROM title)) > 0))
);


--
-- Name: case_links_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.case_links ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.case_links_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: cdr_record; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cdr_record (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    record_type character varying(8) NOT NULL,
    direction character varying(4),
    a_msisdn character varying(16) NOT NULL,
    b_number character varying(21),
    imsi character varying(15),
    imei character varying(16),
    start_time timestamp with time zone NOT NULL,
    duration_s integer DEFAULT 0 NOT NULL,
    cell_id character varying(32),
    lac character varying(16),
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_cdr_record_a_msisdn_e164 CHECK (((a_msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text)),
    CONSTRAINT ck_cdr_record_b_number_format CHECK (((b_number IS NULL) OR ((b_number)::text ~ '^\+?[0-9]{2,20}$'::text))),
    CONSTRAINT ck_cdr_record_direction CHECK (((direction IS NULL) OR ((direction)::text = ANY ((ARRAY['mo'::character varying, 'mt'::character varying])::text[])))),
    CONSTRAINT ck_cdr_record_duration_nonneg CHECK ((duration_s >= 0)),
    CONSTRAINT ck_cdr_record_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_cdr_record_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_cdr_record_record_type CHECK (((record_type)::text = ANY ((ARRAY['voice'::character varying, 'sms'::character varying, 'data'::character varying])::text[]))),
    CONSTRAINT ck_cdr_record_voice_sms_b_number CHECK ((((record_type)::text = 'data'::text) OR (b_number IS NOT NULL))),
    CONSTRAINT ck_cdr_record_voice_sms_direction CHECK ((((record_type)::text = 'data'::text) OR (direction IS NOT NULL)))
);


--
-- Name: COLUMN cdr_record.a_msisdn; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.cdr_record.a_msisdn IS 'E.164 digits without plus sign, e.g. 919876543210; non-Indian numbers are kept and flagged';


--
-- Name: cell_site; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cell_site (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    cell_id character varying(32) NOT NULL,
    site_id character varying(64),
    site_name character varying(200) NOT NULL,
    latitude double precision NOT NULL,
    longitude double precision NOT NULL,
    azimuth smallint,
    coverage_m integer,
    city character varying(100),
    state character varying(100),
    address character varying(300),
    rat character varying(16),
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_cell_site_azimuth_range CHECK (((azimuth IS NULL) OR ((azimuth >= 0) AND (azimuth <= 359)))),
    CONSTRAINT ck_cell_site_coverage_range CHECK (((coverage_m IS NULL) OR ((coverage_m >= 1) AND (coverage_m <= 100000)))),
    CONSTRAINT ck_cell_site_lat_range CHECK (((latitude >= ('-90'::integer)::double precision) AND (latitude <= (90)::double precision))),
    CONSTRAINT ck_cell_site_lon_range CHECK (((longitude >= ('-180'::integer)::double precision) AND (longitude <= (180)::double precision)))
);


--
-- Name: device_artefact; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.device_artefact (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    observed_at timestamp with time zone NOT NULL,
    artefact_type character varying(32) NOT NULL,
    url character varying(2000),
    host character varying(253),
    title character varying(300),
    source character varying(200) NOT NULL,
    note character varying(500),
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_device_artefact_artefact_type CHECK (((artefact_type)::text = ANY ((ARRAY['browser_history'::character varying, 'app_log'::character varying, 'other'::character varying])::text[]))),
    CONSTRAINT ck_device_artefact_has_identity CHECK (((msisdn IS NOT NULL) OR (imsi IS NOT NULL) OR (imei IS NOT NULL))),
    CONSTRAINT ck_device_artefact_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_device_artefact_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_device_artefact_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text)))
);


--
-- Name: exports; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.exports (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    case_id bigint NOT NULL,
    created_by bigint NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    source_type character varying(32) NOT NULL,
    format character varying(8) NOT NULL,
    query jsonb NOT NULL,
    query_sha256 character varying(64) NOT NULL,
    row_count bigint NOT NULL,
    masked boolean NOT NULL,
    grant_id uuid,
    justification text NOT NULL,
    recipient character varying(200),
    storage_path text NOT NULL,
    files jsonb NOT NULL,
    manifest_sha256 character varying(64) NOT NULL,
    signature text NOT NULL,
    key_fingerprint character varying(64) NOT NULL,
    unmask_basis character varying(32),
    deleted_at timestamp with time zone,
    deleted_by character varying(64),
    delete_reason text,
    CONSTRAINT ck_exports_deleted_has_details CHECK ((((deleted_at IS NULL) = (deleted_by IS NULL)) AND ((deleted_at IS NULL) = (delete_reason IS NULL)))),
    CONSTRAINT ck_exports_files_array CHECK ((jsonb_typeof(files) = 'array'::text)),
    CONSTRAINT ck_exports_format CHECK (((format)::text = ANY ((ARRAY['csv'::character varying, 'xlsx'::character varying, 'pdf'::character varying])::text[]))),
    CONSTRAINT ck_exports_justification_len CHECK ((length(TRIM(BOTH FROM justification)) >= 20)),
    CONSTRAINT ck_exports_key_fingerprint_format CHECK (((key_fingerprint)::text ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_exports_manifest_sha256_format CHECK (((manifest_sha256)::text ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_exports_query_object CHECK ((jsonb_typeof(query) = 'object'::text)),
    CONSTRAINT ck_exports_query_sha256_format CHECK (((query_sha256)::text ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_exports_row_count_nonneg CHECK ((row_count >= 0)),
    CONSTRAINT ck_exports_source_type CHECK (((source_type)::text = ANY ((ARRAY['flows'::character varying, 'aaa_sessions'::character varying, 'cdrs'::character varying, 'nat_resolution'::character varying, 'subscriber_timeline'::character varying, 'ti_matches'::character varying, 'anomalies'::character varying, 'case_report'::character varying])::text[]))),
    CONSTRAINT ck_exports_unmask_basis_known CHECK (((unmask_basis IS NULL) OR ((unmask_basis)::text = 'masking_off'::text))),
    CONSTRAINT ck_exports_unmasked_needs_grant CHECK ((masked OR (grant_id IS NOT NULL) OR ((unmask_basis)::text = 'masking_off'::text)))
);


--
-- Name: flow_template; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.flow_template (
    id bigint NOT NULL,
    operator_id smallint NOT NULL,
    protocol character varying(8) NOT NULL,
    exporter_ip inet NOT NULL,
    domain_id bigint NOT NULL,
    template_id integer NOT NULL,
    is_options boolean DEFAULT false NOT NULL,
    fields jsonb NOT NULL,
    received_at timestamp with time zone NOT NULL,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    CONSTRAINT ck_flow_template_domain_id_range CHECK (((domain_id >= 0) AND (domain_id <= '4294967295'::bigint))),
    CONSTRAINT ck_flow_template_fields_array CHECK (((jsonb_typeof(fields) = 'array'::text) AND (jsonb_array_length(fields) > 0))),
    CONSTRAINT ck_flow_template_protocol CHECK (((protocol)::text = ANY ((ARRAY['nfv9'::character varying, 'ipfix'::character varying])::text[]))),
    CONSTRAINT ck_flow_template_template_id_range CHECK (((template_id >= 256) AND (template_id <= 65535)))
);


--
-- Name: flow_template_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.flow_template ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.flow_template_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: geoip_range; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geoip_range (
    id bigint NOT NULL,
    version_id integer NOT NULL,
    network cidr NOT NULL,
    country_code character varying(2),
    region character varying(100),
    city character varying(100),
    latitude double precision,
    longitude double precision,
    asn bigint,
    as_org character varying(200),
    CONSTRAINT ck_geoip_range_asn_range CHECK (((asn IS NULL) OR ((asn >= 0) AND (asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_geoip_range_country_format CHECK (((country_code IS NULL) OR ((country_code)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_geoip_range_lat_range CHECK (((latitude IS NULL) OR ((latitude >= ('-90'::integer)::double precision) AND (latitude <= (90)::double precision)))),
    CONSTRAINT ck_geoip_range_lon_range CHECK (((longitude IS NULL) OR ((longitude >= ('-180'::integer)::double precision) AND (longitude <= (180)::double precision))))
);


--
-- Name: geoip_range_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.geoip_range ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.geoip_range_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: geoip_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.geoip_version (
    id integer NOT NULL,
    source character varying(64) NOT NULL,
    version_label character varying(64) NOT NULL,
    sha256 character varying(64) NOT NULL,
    record_count bigint DEFAULT 0 NOT NULL,
    is_active boolean DEFAULT false NOT NULL,
    loaded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_geoip_version_record_count_nonneg CHECK ((record_count >= 0)),
    CONSTRAINT ck_geoip_version_sha256_format CHECK (((sha256)::text ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: geoip_version_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.geoip_version ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.geoip_version_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ingest_batches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ingest_batches (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_kind character varying(16) NOT NULL,
    data_kind character varying(16) NOT NULL,
    original_filename character varying(512),
    file_size_bytes bigint,
    sha256 character varying(64) NOT NULL,
    legal_ref character varying(200),
    received_by character varying(200) NOT NULL,
    received_at timestamp with time zone NOT NULL,
    transport character varying(64) NOT NULL,
    storage_path text,
    parser_name character varying(64),
    parser_version character varying(32),
    status character varying(16) DEFAULT 'received'::character varying NOT NULL,
    records_received bigint DEFAULT 0 NOT NULL,
    records_parsed bigint DEFAULT 0 NOT NULL,
    records_rejected bigint DEFAULT 0 NOT NULL,
    error_detail text,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    attempt smallint DEFAULT 1 NOT NULL,
    deleted_at timestamp with time zone,
    deleted_by character varying(200),
    delete_reason character varying(500),
    CONSTRAINT ck_ingest_batches_attempt_range CHECK (((attempt >= 1) AND (attempt <= 100))),
    CONSTRAINT ck_ingest_batches_completed_after_received CHECK (((completed_at IS NULL) OR (completed_at >= received_at))),
    CONSTRAINT ck_ingest_batches_completed_counts_balance CHECK ((((status)::text <> 'completed'::text) OR (records_received = (records_parsed + records_rejected)))),
    CONSTRAINT ck_ingest_batches_counts_nonneg CHECK (((records_received >= 0) AND (records_parsed >= 0) AND (records_rejected >= 0))),
    CONSTRAINT ck_ingest_batches_data_kind CHECK (((data_kind)::text = ANY ((ARRAY['ipdr_csv'::character varying, 'cgnat_log'::character varying, 'radius_acct'::character varying, 'cdr_csv'::character varying, 'netflow_v5'::character varying, 'netflow_v9'::character varying, 'ipfix'::character varying, 'sflow'::character varying, 'pgw_cdr'::character varying, 'case_workbook'::character varying])::text[]))),
    CONSTRAINT ck_ingest_batches_deleted_has_details CHECK ((((status)::text = 'deleted'::text) = ((deleted_at IS NOT NULL) AND (deleted_by IS NOT NULL) AND (delete_reason IS NOT NULL)))),
    CONSTRAINT ck_ingest_batches_file_has_name CHECK ((((source_kind)::text <> 'file'::text) OR (original_filename IS NOT NULL))),
    CONSTRAINT ck_ingest_batches_file_size_nonneg CHECK (((file_size_bytes IS NULL) OR (file_size_bytes >= 0))),
    CONSTRAINT ck_ingest_batches_sha256_format CHECK (((sha256)::text ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_ingest_batches_source_kind CHECK (((source_kind)::text = ANY ((ARRAY['file'::character varying, 'flow_collector'::character varying])::text[]))),
    CONSTRAINT ck_ingest_batches_status CHECK (((status)::text = ANY ((ARRAY['received'::character varying, 'parsing'::character varying, 'completed'::character varying, 'failed'::character varying, 'deleted'::character varying])::text[]))),
    CONSTRAINT ck_ingest_batches_terminal_has_time CHECK ((((status)::text <> ALL ((ARRAY['completed'::character varying, 'failed'::character varying])::text[])) OR (completed_at IS NOT NULL)))
);


--
-- Name: ingest_rejects; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ingest_rejects (
    id bigint NOT NULL,
    batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    reason_code character varying(64) NOT NULL,
    reason_detail text NOT NULL,
    raw_excerpt text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ingest_rejects_raw_excerpt_len CHECK (((raw_excerpt IS NULL) OR (length(raw_excerpt) <= 2000))),
    CONSTRAINT ck_ingest_rejects_reason_code_format CHECK (((reason_code)::text ~ '^[a-z0-9_]{1,64}$'::text))
);


--
-- Name: ingest_rejects_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.ingest_rejects ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.ingest_rejects_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ipdr_flow; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
)
PARTITION BY RANGE (session_start);


--
-- Name: COLUMN ipdr_flow.msisdn; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.ipdr_flow.msisdn IS 'E.164 digits without plus sign, e.g. 919876543210; non-Indian numbers are kept and flagged';


--
-- Name: ipdr_flow_default; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_default (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261027; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261027 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261028; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261028 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261029; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261029 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261030; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261030 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261031; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261031 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261101; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261101 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261102; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261102 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261103; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261103 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261104; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261104 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261105; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261105 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261106; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261106 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261107; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261107 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261108; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261108 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: ipdr_flow_p20261109; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ipdr_flow_p20261109 (
    event_id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    source_type character varying(8) NOT NULL,
    session_start timestamp with time zone NOT NULL,
    session_end timestamp with time zone NOT NULL,
    duration_ms bigint GENERATED ALWAYS AS (((EXTRACT(epoch FROM (session_end - session_start)) * (1000)::numeric))::bigint) STORED,
    subscriber_ip inet NOT NULL,
    subscriber_port integer,
    nat_public_ip inet,
    nat_public_port integer,
    dst_ip inet NOT NULL,
    dst_port integer,
    dst_domain character varying(253),
    domain_source character varying(8),
    protocol smallint NOT NULL,
    app_protocol character varying(32),
    bytes_up bigint DEFAULT 0 NOT NULL,
    bytes_down bigint DEFAULT 0 NOT NULL,
    packets_up bigint DEFAULT 0 NOT NULL,
    packets_down bigint DEFAULT 0 NOT NULL,
    sampling_rate integer DEFAULT 1 NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    imeisv character varying(16),
    attribution character varying(8) DEFAULT 'none'::character varying NOT NULL,
    attribution_ref uuid,
    session_type character varying(32),
    apn character varying(100),
    rat_type character varying(16),
    cell_id character varying(32),
    geo_dst_country character varying(2),
    geo_dst_region character varying(100),
    geo_dst_city character varying(100),
    geo_dst_lat double precision,
    geo_dst_lon double precision,
    dst_asn bigint,
    dst_as_org character varying(200),
    geoip_version_id integer,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ipdr_flow_aaa_join_has_ref CHECK ((((attribution)::text <> 'aaa_join'::text) OR (attribution_ref IS NOT NULL))),
    CONSTRAINT ck_ipdr_flow_attribution CHECK (((attribution)::text = ANY ((ARRAY['native'::character varying, 'aaa_join'::character varying, 'none'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_counters_nonneg CHECK (((bytes_up >= 0) AND (bytes_down >= 0) AND (packets_up >= 0) AND (packets_down >= 0))),
    CONSTRAINT ck_ipdr_flow_domain_has_source CHECK (((dst_domain IS NULL) = (domain_source IS NULL))),
    CONSTRAINT ck_ipdr_flow_domain_source CHECK (((domain_source IS NULL) OR ((domain_source)::text = ANY ((ARRAY['observed'::character varying, 'sni'::character varying, 'dns'::character varying, 'inferred'::character varying])::text[])))),
    CONSTRAINT ck_ipdr_flow_dst_asn_range CHECK (((dst_asn IS NULL) OR ((dst_asn >= 0) AND (dst_asn <= '4294967295'::bigint)))),
    CONSTRAINT ck_ipdr_flow_dst_port_range CHECK (((dst_port IS NULL) OR ((dst_port >= 0) AND (dst_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_geo_country_format CHECK (((geo_dst_country IS NULL) OR ((geo_dst_country)::text ~ '^[A-Z]{2}$'::text))),
    CONSTRAINT ck_ipdr_flow_geo_lat_range CHECK (((geo_dst_lat IS NULL) OR ((geo_dst_lat >= ('-90'::integer)::double precision) AND (geo_dst_lat <= (90)::double precision)))),
    CONSTRAINT ck_ipdr_flow_geo_lon_range CHECK (((geo_dst_lon IS NULL) OR ((geo_dst_lon >= ('-180'::integer)::double precision) AND (geo_dst_lon <= (180)::double precision)))),
    CONSTRAINT ck_ipdr_flow_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imeisv_format CHECK (((imeisv IS NULL) OR ((imeisv)::text ~ '^[0-9]{16}$'::text))),
    CONSTRAINT ck_ipdr_flow_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_ipdr_flow_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_ipdr_flow_nat_public_port_range CHECK (((nat_public_port IS NULL) OR ((nat_public_port >= 0) AND (nat_public_port <= 65535)))),
    CONSTRAINT ck_ipdr_flow_protocol_range CHECK (((protocol >= 0) AND (protocol <= 255))),
    CONSTRAINT ck_ipdr_flow_sampling_rate_pos CHECK ((sampling_rate >= 1)),
    CONSTRAINT ck_ipdr_flow_session_order CHECK ((session_end >= session_start)),
    CONSTRAINT ck_ipdr_flow_source_type CHECK (((source_type)::text = ANY ((ARRAY['ipfix'::character varying, 'nfv9'::character varying, 'nfv5'::character varying, 'sflow'::character varying, 'prop'::character varying])::text[]))),
    CONSTRAINT ck_ipdr_flow_subscriber_port_range CHECK (((subscriber_port IS NULL) OR ((subscriber_port >= 0) AND (subscriber_port <= 65535))))
);


--
-- Name: mfa_recovery_code; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.mfa_recovery_code (
    id bigint NOT NULL,
    user_id bigint NOT NULL,
    code_hash text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    used_at timestamp with time zone,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_mfa_recovery_code_hash_argon2id CHECK ((code_hash ~~ '$argon2id$%'::text)),
    CONSTRAINT ck_mfa_recovery_code_used_or_revoked CHECK (((used_at IS NULL) OR (revoked_at IS NULL)))
);


--
-- Name: mfa_recovery_code_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.mfa_recovery_code ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.mfa_recovery_code_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: nat_translation; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.nat_translation (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    nat_device character varying(100) NOT NULL,
    realm character varying(100),
    private_ip inet NOT NULL,
    private_port integer,
    public_ip inet NOT NULL,
    port_start integer NOT NULL,
    port_end integer NOT NULL,
    protocol smallint,
    alloc_start timestamp with time zone NOT NULL,
    alloc_end timestamp with time zone,
    event_kind character varying(8) NOT NULL,
    port_range int4range GENERATED ALWAYS AS (
CASE
    WHEN (port_start <= port_end) THEN int4range(port_start, port_end, '[]'::text)
    ELSE NULL::int4range
END) STORED,
    alloc_period tstzrange GENERATED ALWAYS AS (
CASE
    WHEN ((alloc_end IS NULL) OR (alloc_end >= alloc_start)) THEN tstzrange(alloc_start, alloc_end, '[]'::text)
    ELSE NULL::tstzrange
END) STORED,
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_nat_translation_alloc_order CHECK (((alloc_end IS NULL) OR (alloc_end >= alloc_start))),
    CONSTRAINT ck_nat_translation_event_kind CHECK (((event_kind)::text = ANY ((ARRAY['session'::character varying, 'pba'::character varying])::text[]))),
    CONSTRAINT ck_nat_translation_port_order CHECK ((port_start <= port_end)),
    CONSTRAINT ck_nat_translation_port_range CHECK ((((port_start >= 0) AND (port_start <= 65535)) AND ((port_end >= 0) AND (port_end <= 65535)))),
    CONSTRAINT ck_nat_translation_private_port_range CHECK (((private_port IS NULL) OR ((private_port >= 0) AND (private_port <= 65535)))),
    CONSTRAINT ck_nat_translation_protocol_range CHECK (((protocol IS NULL) OR ((protocol >= 0) AND (protocol <= 255)))),
    CONSTRAINT ck_nat_translation_session_single_port CHECK ((((event_kind)::text <> 'session'::text) OR (port_start = port_end)))
);


--
-- Name: operators; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.operators (
    id smallint NOT NULL,
    code character varying(32) NOT NULL,
    name character varying(200) NOT NULL,
    operator_type character varying(16) NOT NULL,
    mcc character varying(3),
    mnc character varying(3),
    timezone character varying(64) DEFAULT 'Asia/Kolkata'::character varying NOT NULL,
    clock_skew_tolerance_ms integer DEFAULT 2000 NOT NULL,
    active boolean DEFAULT true NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    subscriber_networks cidr[] DEFAULT '{}'::cidr[] NOT NULL,
    CONSTRAINT ck_operators_clock_skew_range CHECK (((clock_skew_tolerance_ms >= 0) AND (clock_skew_tolerance_ms <= 600000))),
    CONSTRAINT ck_operators_code_format CHECK (((code)::text ~ '^[A-Z0-9_]{2,32}$'::text)),
    CONSTRAINT ck_operators_mcc_format CHECK (((mcc IS NULL) OR ((mcc)::text ~ '^[0-9]{3}$'::text))),
    CONSTRAINT ck_operators_mcc_india CHECK (((mcc IS NULL) OR ((mcc)::text = ANY ((ARRAY['404'::character varying, '405'::character varying])::text[])))),
    CONSTRAINT ck_operators_mnc_format CHECK (((mnc IS NULL) OR ((mnc)::text ~ '^[0-9]{2,3}$'::text))),
    CONSTRAINT ck_operators_operator_type CHECK (((operator_type)::text = ANY ((ARRAY['mobile'::character varying, 'fixed'::character varying, 'isp'::character varying])::text[])))
);


--
-- Name: COLUMN operators.timezone; Type: COMMENT; Schema: public; Owner: -
--

COMMENT ON COLUMN public.operators.timezone IS 'IANA zone of the operator''s local timestamps; default Asia/Kolkata (IST, UTC+05:30)';


--
-- Name: operators_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.operators ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.operators_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: subscriber_profile; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.subscriber_profile (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    operator_id smallint NOT NULL,
    msisdn character varying(16),
    imsi character varying(15),
    imei character varying(16),
    full_name character varying(200) NOT NULL,
    address character varying(500),
    city character varying(100),
    state character varying(100),
    pincode character varying(10),
    email character varying(254),
    alt_msisdn character varying(16),
    id_document character varying(120),
    connection_type character varying(16),
    activation_date date,
    device_model character varying(100),
    ingest_batch_id uuid NOT NULL,
    source_record_ref character varying(200) NOT NULL,
    supersedes uuid,
    ingest_time timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_subscriber_profile_alt_msisdn_e164 CHECK (((alt_msisdn IS NULL) OR ((alt_msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text))),
    CONSTRAINT ck_subscriber_profile_has_identity CHECK (((msisdn IS NOT NULL) OR (imsi IS NOT NULL))),
    CONSTRAINT ck_subscriber_profile_imei_format CHECK (((imei IS NULL) OR ((imei)::text ~ '^[0-9]{14,16}$'::text))),
    CONSTRAINT ck_subscriber_profile_imsi_format CHECK (((imsi IS NULL) OR ((imsi)::text ~ '^[0-9]{14,15}$'::text))),
    CONSTRAINT ck_subscriber_profile_msisdn_e164 CHECK (((msisdn IS NULL) OR ((msisdn)::text ~ '^[1-9][0-9]{7,14}$'::text)))
);


--
-- Name: ti_feed_snapshot; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ti_feed_snapshot (
    id integer NOT NULL,
    feed character varying(64) NOT NULL,
    version_label character varying(64) NOT NULL,
    source_url text,
    sha256 character varying(64) NOT NULL,
    retrieved_at timestamp with time zone NOT NULL,
    indicator_count bigint DEFAULT 0 NOT NULL,
    loaded_at timestamp with time zone DEFAULT now() NOT NULL,
    loaded_by character varying(64),
    CONSTRAINT ck_ti_feed_snapshot_feed_format CHECK (((feed)::text ~ '^[a-z0-9_]{2,64}$'::text)),
    CONSTRAINT ck_ti_feed_snapshot_indicator_count_nonneg CHECK ((indicator_count >= 0)),
    CONSTRAINT ck_ti_feed_snapshot_sha256_format CHECK (((sha256)::text ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: ti_feed_snapshot_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.ti_feed_snapshot ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.ti_feed_snapshot_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ti_indicator; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ti_indicator (
    id bigint NOT NULL,
    snapshot_id integer NOT NULL,
    indicator_type character varying(8) NOT NULL,
    ip_network cidr,
    domain character varying(253),
    url text,
    category character varying(16) NOT NULL,
    confidence smallint NOT NULL,
    score smallint NOT NULL,
    first_seen timestamp with time zone,
    valid_from timestamp with time zone NOT NULL,
    valid_to timestamp with time zone,
    description text,
    match_subdomains boolean DEFAULT false NOT NULL,
    CONSTRAINT ck_ti_indicator_category CHECK (((category)::text = ANY ((ARRAY['malware'::character varying, 'phishing'::character varying, 'botnet_cc'::character varying, 'darkweb_gateway'::character varying, 'tor_exit'::character varying, 'tor_relay'::character varying, 'vpn'::character varying, 'proxy'::character varying, 'hosting'::character varying, 'malicious'::character varying])::text[]))),
    CONSTRAINT ck_ti_indicator_confidence_range CHECK (((confidence >= 0) AND (confidence <= 100))),
    CONSTRAINT ck_ti_indicator_domain_lowercase CHECK (((domain IS NULL) OR ((domain)::text = lower((domain)::text)))),
    CONSTRAINT ck_ti_indicator_indicator_type CHECK (((indicator_type)::text = ANY ((ARRAY['ip'::character varying, 'cidr'::character varying, 'domain'::character varying, 'url'::character varying])::text[]))),
    CONSTRAINT ck_ti_indicator_ip_is_host CHECK ((((indicator_type)::text <> 'ip'::text) OR (masklen((ip_network)::inet) =
CASE family((ip_network)::inet)
    WHEN 4 THEN 32
    ELSE 128
END))),
    CONSTRAINT ck_ti_indicator_score_range CHECK (((score >= 0) AND (score <= 100))),
    CONSTRAINT ck_ti_indicator_subdomains_domain_only CHECK (((NOT match_subdomains) OR ((indicator_type)::text = 'domain'::text))),
    CONSTRAINT ck_ti_indicator_validity_order CHECK (((valid_to IS NULL) OR (valid_to >= valid_from))),
    CONSTRAINT ck_ti_indicator_value_matches_type CHECK (((((indicator_type)::text = ANY ((ARRAY['ip'::character varying, 'cidr'::character varying])::text[])) AND (ip_network IS NOT NULL) AND (domain IS NULL) AND (url IS NULL)) OR (((indicator_type)::text = 'domain'::text) AND (domain IS NOT NULL) AND (ip_network IS NULL) AND (url IS NULL)) OR (((indicator_type)::text = 'url'::text) AND (url IS NOT NULL) AND (ip_network IS NULL))))
);


--
-- Name: ti_indicator_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.ti_indicator ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.ti_indicator_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: ti_match; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.ti_match (
    id bigint NOT NULL,
    event_id uuid NOT NULL,
    session_start timestamp with time zone NOT NULL,
    indicator_id bigint NOT NULL,
    category character varying(16) NOT NULL,
    matched_on character varying(16) NOT NULL,
    match_mode character varying(8) NOT NULL,
    matched_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_ti_match_category CHECK (((category)::text = ANY ((ARRAY['malware'::character varying, 'phishing'::character varying, 'botnet_cc'::character varying, 'darkweb_gateway'::character varying, 'tor_exit'::character varying, 'tor_relay'::character varying, 'vpn'::character varying, 'proxy'::character varying, 'hosting'::character varying, 'malicious'::character varying])::text[]))),
    CONSTRAINT ck_ti_match_match_mode CHECK (((match_mode)::text = ANY ((ARRAY['realtime'::character varying, 'retro'::character varying])::text[]))),
    CONSTRAINT ck_ti_match_matched_on CHECK (((matched_on)::text = ANY ((ARRAY['dst_ip'::character varying, 'dst_domain'::character varying])::text[])))
);


--
-- Name: ti_match_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

ALTER TABLE public.ti_match ALTER COLUMN id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME public.ti_match_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: unmask_grants; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.unmask_grants (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    user_id bigint NOT NULL,
    case_id bigint NOT NULL,
    justification text NOT NULL,
    requested_at timestamp with time zone DEFAULT now() NOT NULL,
    expires_at timestamp with time zone NOT NULL,
    approved_by bigint,
    approved_at timestamp with time zone,
    revoked_by bigint,
    revoked_at timestamp with time zone,
    CONSTRAINT ck_unmask_grants_approval_pair CHECK (((approved_by IS NULL) = (approved_at IS NULL))),
    CONSTRAINT ck_unmask_grants_justification_len CHECK ((length(TRIM(BOTH FROM justification)) >= 20)),
    CONSTRAINT ck_unmask_grants_no_self_approval CHECK (((approved_by IS NULL) OR (approved_by <> user_id))),
    CONSTRAINT ck_unmask_grants_revocation_pair CHECK (((revoked_by IS NULL) = (revoked_at IS NULL))),
    CONSTRAINT ck_unmask_grants_time_box CHECK (((expires_at > requested_at) AND (expires_at <= (requested_at + '24:00:00'::interval))))
);


--
-- Name: user_role; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.user_role (
    user_id bigint NOT NULL,
    role_id smallint NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL,
    granted_by bigint
);


--
-- Name: ipdr_flow_default; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_default DEFAULT;


--
-- Name: ipdr_flow_p20261027; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261027 FOR VALUES FROM ('2026-10-27 00:00:00+00') TO ('2026-10-28 00:00:00+00');


--
-- Name: ipdr_flow_p20261028; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261028 FOR VALUES FROM ('2026-10-28 00:00:00+00') TO ('2026-10-29 00:00:00+00');


--
-- Name: ipdr_flow_p20261029; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261029 FOR VALUES FROM ('2026-10-29 00:00:00+00') TO ('2026-10-30 00:00:00+00');


--
-- Name: ipdr_flow_p20261030; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261030 FOR VALUES FROM ('2026-10-30 00:00:00+00') TO ('2026-10-31 00:00:00+00');


--
-- Name: ipdr_flow_p20261031; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261031 FOR VALUES FROM ('2026-10-31 00:00:00+00') TO ('2026-11-01 00:00:00+00');


--
-- Name: ipdr_flow_p20261101; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261101 FOR VALUES FROM ('2026-11-01 00:00:00+00') TO ('2026-11-02 00:00:00+00');


--
-- Name: ipdr_flow_p20261102; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261102 FOR VALUES FROM ('2026-11-02 00:00:00+00') TO ('2026-11-03 00:00:00+00');


--
-- Name: ipdr_flow_p20261103; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261103 FOR VALUES FROM ('2026-11-03 00:00:00+00') TO ('2026-11-04 00:00:00+00');


--
-- Name: ipdr_flow_p20261104; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261104 FOR VALUES FROM ('2026-11-04 00:00:00+00') TO ('2026-11-05 00:00:00+00');


--
-- Name: ipdr_flow_p20261105; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261105 FOR VALUES FROM ('2026-11-05 00:00:00+00') TO ('2026-11-06 00:00:00+00');


--
-- Name: ipdr_flow_p20261106; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261106 FOR VALUES FROM ('2026-11-06 00:00:00+00') TO ('2026-11-07 00:00:00+00');


--
-- Name: ipdr_flow_p20261107; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261107 FOR VALUES FROM ('2026-11-07 00:00:00+00') TO ('2026-11-08 00:00:00+00');


--
-- Name: ipdr_flow_p20261108; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261108 FOR VALUES FROM ('2026-11-08 00:00:00+00') TO ('2026-11-09 00:00:00+00');


--
-- Name: ipdr_flow_p20261109; Type: TABLE ATTACH; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261109 FOR VALUES FROM ('2026-11-09 00:00:00+00') TO ('2026-11-10 00:00:00+00');


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: ipdr_flow pk_ipdr_flow; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow
    ADD CONSTRAINT pk_ipdr_flow PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_default ipdr_flow_default_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_default
    ADD CONSTRAINT ipdr_flow_default_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261027 ipdr_flow_p20261027_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261027
    ADD CONSTRAINT ipdr_flow_p20261027_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261028 ipdr_flow_p20261028_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261028
    ADD CONSTRAINT ipdr_flow_p20261028_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261029 ipdr_flow_p20261029_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261029
    ADD CONSTRAINT ipdr_flow_p20261029_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261030 ipdr_flow_p20261030_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261030
    ADD CONSTRAINT ipdr_flow_p20261030_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261031 ipdr_flow_p20261031_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261031
    ADD CONSTRAINT ipdr_flow_p20261031_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261101 ipdr_flow_p20261101_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261101
    ADD CONSTRAINT ipdr_flow_p20261101_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261102 ipdr_flow_p20261102_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261102
    ADD CONSTRAINT ipdr_flow_p20261102_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261103 ipdr_flow_p20261103_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261103
    ADD CONSTRAINT ipdr_flow_p20261103_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261104 ipdr_flow_p20261104_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261104
    ADD CONSTRAINT ipdr_flow_p20261104_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261105 ipdr_flow_p20261105_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261105
    ADD CONSTRAINT ipdr_flow_p20261105_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261106 ipdr_flow_p20261106_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261106
    ADD CONSTRAINT ipdr_flow_p20261106_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261107 ipdr_flow_p20261107_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261107
    ADD CONSTRAINT ipdr_flow_p20261107_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261108 ipdr_flow_p20261108_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261108
    ADD CONSTRAINT ipdr_flow_p20261108_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: ipdr_flow_p20261109 ipdr_flow_p20261109_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ipdr_flow_p20261109
    ADD CONSTRAINT ipdr_flow_p20261109_pkey PRIMARY KEY (event_id, session_start);


--
-- Name: aaa_session pk_aaa_session; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.aaa_session
    ADD CONSTRAINT pk_aaa_session PRIMARY KEY (id);


--
-- Name: anomaly pk_anomaly; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly
    ADD CONSTRAINT pk_anomaly PRIMARY KEY (id);


--
-- Name: anomaly_run pk_anomaly_run; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly_run
    ADD CONSTRAINT pk_anomaly_run PRIMARY KEY (id);


--
-- Name: app_role pk_app_role; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_role
    ADD CONSTRAINT pk_app_role PRIMARY KEY (id);


--
-- Name: app_user pk_app_user; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_user
    ADD CONSTRAINT pk_app_user PRIMARY KEY (id);


--
-- Name: audit_ledger pk_audit_ledger; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_ledger
    ADD CONSTRAINT pk_audit_ledger PRIMARY KEY (seq);


--
-- Name: case_links pk_case_links; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT pk_case_links PRIMARY KEY (id);


--
-- Name: cdr_record pk_cdr_record; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_record
    ADD CONSTRAINT pk_cdr_record PRIMARY KEY (id);


--
-- Name: cell_site pk_cell_site; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cell_site
    ADD CONSTRAINT pk_cell_site PRIMARY KEY (id);


--
-- Name: device_artefact pk_device_artefact; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_artefact
    ADD CONSTRAINT pk_device_artefact PRIMARY KEY (id);


--
-- Name: exports pk_exports; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exports
    ADD CONSTRAINT pk_exports PRIMARY KEY (id);


--
-- Name: flow_template pk_flow_template; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_template
    ADD CONSTRAINT pk_flow_template PRIMARY KEY (id);


--
-- Name: geoip_range pk_geoip_range; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geoip_range
    ADD CONSTRAINT pk_geoip_range PRIMARY KEY (id);


--
-- Name: geoip_version pk_geoip_version; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geoip_version
    ADD CONSTRAINT pk_geoip_version PRIMARY KEY (id);


--
-- Name: ingest_batches pk_ingest_batches; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ingest_batches
    ADD CONSTRAINT pk_ingest_batches PRIMARY KEY (id);


--
-- Name: ingest_rejects pk_ingest_rejects; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ingest_rejects
    ADD CONSTRAINT pk_ingest_rejects PRIMARY KEY (id);


--
-- Name: mfa_recovery_code pk_mfa_recovery_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mfa_recovery_code
    ADD CONSTRAINT pk_mfa_recovery_code PRIMARY KEY (id);


--
-- Name: nat_translation pk_nat_translation; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nat_translation
    ADD CONSTRAINT pk_nat_translation PRIMARY KEY (id);


--
-- Name: operators pk_operators; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operators
    ADD CONSTRAINT pk_operators PRIMARY KEY (id);


--
-- Name: subscriber_profile pk_subscriber_profile; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriber_profile
    ADD CONSTRAINT pk_subscriber_profile PRIMARY KEY (id);


--
-- Name: ti_feed_snapshot pk_ti_feed_snapshot; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_feed_snapshot
    ADD CONSTRAINT pk_ti_feed_snapshot PRIMARY KEY (id);


--
-- Name: ti_indicator pk_ti_indicator; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_indicator
    ADD CONSTRAINT pk_ti_indicator PRIMARY KEY (id);


--
-- Name: ti_match pk_ti_match; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_match
    ADD CONSTRAINT pk_ti_match PRIMARY KEY (id);


--
-- Name: unmask_grants pk_unmask_grants; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unmask_grants
    ADD CONSTRAINT pk_unmask_grants PRIMARY KEY (id);


--
-- Name: user_role pk_user_role; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_role
    ADD CONSTRAINT pk_user_role PRIMARY KEY (user_id, role_id);


--
-- Name: app_role uq_app_role_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_role
    ADD CONSTRAINT uq_app_role_code UNIQUE (code);


--
-- Name: app_user uq_app_user_username; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.app_user
    ADD CONSTRAINT uq_app_user_username UNIQUE (username);


--
-- Name: audit_ledger uq_audit_ledger_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_ledger
    ADD CONSTRAINT uq_audit_ledger_hash UNIQUE (hash);


--
-- Name: audit_ledger uq_audit_ledger_prev_hash; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_ledger
    ADD CONSTRAINT uq_audit_ledger_prev_hash UNIQUE (prev_hash);


--
-- Name: case_links uq_case_links_case_ref; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT uq_case_links_case_ref UNIQUE (case_ref);


--
-- Name: geoip_version uq_geoip_version_source_version_label; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geoip_version
    ADD CONSTRAINT uq_geoip_version_source_version_label UNIQUE (source, version_label);


--
-- Name: operators uq_operators_code; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.operators
    ADD CONSTRAINT uq_operators_code UNIQUE (code);


--
-- Name: ti_feed_snapshot uq_ti_feed_snapshot_feed_version_label; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_feed_snapshot
    ADD CONSTRAINT uq_ti_feed_snapshot_feed_version_label UNIQUE (feed, version_label);


--
-- Name: ti_match uq_ti_match_event_indicator; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_match
    ADD CONSTRAINT uq_ti_match_event_indicator UNIQUE (event_id, session_start, indicator_id);


--
-- Name: ix_ipdr_flow_dst_domain_trgm; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_dst_domain_trgm ON ONLY public.ipdr_flow USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_default_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_dst_domain_idx ON public.ipdr_flow_default USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ix_ipdr_flow_dst_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_dst_domain ON ONLY public.ipdr_flow USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_default_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_dst_domain_session_start_idx ON public.ipdr_flow_default USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ix_ipdr_flow_dst_ip; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_dst_ip ON ONLY public.ipdr_flow USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_default_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_dst_ip_session_start_idx ON public.ipdr_flow_default USING btree (dst_ip, session_start);


--
-- Name: ix_ipdr_flow_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_imei ON ONLY public.ipdr_flow USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_default_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_imei_session_start_idx ON public.ipdr_flow_default USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ix_ipdr_flow_imsi; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_imsi ON ONLY public.ipdr_flow USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_default_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_imsi_session_start_idx ON public.ipdr_flow_default USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ix_ipdr_flow_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_ingest_batch_id ON ONLY public.ipdr_flow USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_default_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_ingest_batch_id_idx ON public.ipdr_flow_default USING btree (ingest_batch_id);


--
-- Name: ix_ipdr_flow_msisdn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_msisdn ON ONLY public.ipdr_flow USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_default_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_msisdn_session_start_idx ON public.ipdr_flow_default USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ix_ipdr_flow_nat_public; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_nat_public ON ONLY public.ipdr_flow USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_default_nat_public_ip_nat_public_port_session_sta_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_nat_public_ip_nat_public_port_session_sta_idx ON public.ipdr_flow_default USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ix_ipdr_flow_subscriber; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ipdr_flow_subscriber ON ONLY public.ipdr_flow USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_default_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_default_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_default USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261027_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_dst_domain_idx ON public.ipdr_flow_p20261027 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_dst_domain_session_start_idx ON public.ipdr_flow_p20261027 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_dst_ip_session_start_idx ON public.ipdr_flow_p20261027 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261027_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_imei_session_start_idx ON public.ipdr_flow_p20261027 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_imsi_session_start_idx ON public.ipdr_flow_p20261027 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_ingest_batch_id_idx ON public.ipdr_flow_p20261027 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261027_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_msisdn_session_start_idx ON public.ipdr_flow_p20261027 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261027 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261027_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261027_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261027 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261028_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_dst_domain_idx ON public.ipdr_flow_p20261028 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_dst_domain_session_start_idx ON public.ipdr_flow_p20261028 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_dst_ip_session_start_idx ON public.ipdr_flow_p20261028 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261028_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_imei_session_start_idx ON public.ipdr_flow_p20261028 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_imsi_session_start_idx ON public.ipdr_flow_p20261028 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_ingest_batch_id_idx ON public.ipdr_flow_p20261028 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261028_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_msisdn_session_start_idx ON public.ipdr_flow_p20261028 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261028 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261028_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261028_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261028 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261029_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_dst_domain_idx ON public.ipdr_flow_p20261029 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_dst_domain_session_start_idx ON public.ipdr_flow_p20261029 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_dst_ip_session_start_idx ON public.ipdr_flow_p20261029 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261029_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_imei_session_start_idx ON public.ipdr_flow_p20261029 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_imsi_session_start_idx ON public.ipdr_flow_p20261029 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_ingest_batch_id_idx ON public.ipdr_flow_p20261029 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261029_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_msisdn_session_start_idx ON public.ipdr_flow_p20261029 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261029 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261029_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261029_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261029 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261030_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_dst_domain_idx ON public.ipdr_flow_p20261030 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_dst_domain_session_start_idx ON public.ipdr_flow_p20261030 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_dst_ip_session_start_idx ON public.ipdr_flow_p20261030 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261030_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_imei_session_start_idx ON public.ipdr_flow_p20261030 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_imsi_session_start_idx ON public.ipdr_flow_p20261030 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_ingest_batch_id_idx ON public.ipdr_flow_p20261030 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261030_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_msisdn_session_start_idx ON public.ipdr_flow_p20261030 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261030 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261030_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261030_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261030 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261031_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_dst_domain_idx ON public.ipdr_flow_p20261031 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_dst_domain_session_start_idx ON public.ipdr_flow_p20261031 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_dst_ip_session_start_idx ON public.ipdr_flow_p20261031 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261031_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_imei_session_start_idx ON public.ipdr_flow_p20261031 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_imsi_session_start_idx ON public.ipdr_flow_p20261031 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_ingest_batch_id_idx ON public.ipdr_flow_p20261031 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261031_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_msisdn_session_start_idx ON public.ipdr_flow_p20261031 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261031 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261031_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261031_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261031 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261101_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_dst_domain_idx ON public.ipdr_flow_p20261101 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_dst_domain_session_start_idx ON public.ipdr_flow_p20261101 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_dst_ip_session_start_idx ON public.ipdr_flow_p20261101 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261101_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_imei_session_start_idx ON public.ipdr_flow_p20261101 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_imsi_session_start_idx ON public.ipdr_flow_p20261101 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_ingest_batch_id_idx ON public.ipdr_flow_p20261101 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261101_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_msisdn_session_start_idx ON public.ipdr_flow_p20261101 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261101 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261101_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261101_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261101 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261102_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_dst_domain_idx ON public.ipdr_flow_p20261102 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_dst_domain_session_start_idx ON public.ipdr_flow_p20261102 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_dst_ip_session_start_idx ON public.ipdr_flow_p20261102 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261102_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_imei_session_start_idx ON public.ipdr_flow_p20261102 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_imsi_session_start_idx ON public.ipdr_flow_p20261102 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_ingest_batch_id_idx ON public.ipdr_flow_p20261102 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261102_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_msisdn_session_start_idx ON public.ipdr_flow_p20261102 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261102 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261102_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261102_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261102 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261103_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_dst_domain_idx ON public.ipdr_flow_p20261103 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_dst_domain_session_start_idx ON public.ipdr_flow_p20261103 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_dst_ip_session_start_idx ON public.ipdr_flow_p20261103 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261103_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_imei_session_start_idx ON public.ipdr_flow_p20261103 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_imsi_session_start_idx ON public.ipdr_flow_p20261103 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_ingest_batch_id_idx ON public.ipdr_flow_p20261103 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261103_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_msisdn_session_start_idx ON public.ipdr_flow_p20261103 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261103 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261103_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261103_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261103 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261104_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_dst_domain_idx ON public.ipdr_flow_p20261104 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_dst_domain_session_start_idx ON public.ipdr_flow_p20261104 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_dst_ip_session_start_idx ON public.ipdr_flow_p20261104 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261104_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_imei_session_start_idx ON public.ipdr_flow_p20261104 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_imsi_session_start_idx ON public.ipdr_flow_p20261104 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_ingest_batch_id_idx ON public.ipdr_flow_p20261104 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261104_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_msisdn_session_start_idx ON public.ipdr_flow_p20261104 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261104 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261104_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261104_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261104 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261105_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_dst_domain_idx ON public.ipdr_flow_p20261105 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_dst_domain_session_start_idx ON public.ipdr_flow_p20261105 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_dst_ip_session_start_idx ON public.ipdr_flow_p20261105 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261105_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_imei_session_start_idx ON public.ipdr_flow_p20261105 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_imsi_session_start_idx ON public.ipdr_flow_p20261105 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_ingest_batch_id_idx ON public.ipdr_flow_p20261105 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261105_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_msisdn_session_start_idx ON public.ipdr_flow_p20261105 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261105 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261105_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261105_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261105 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261106_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_dst_domain_idx ON public.ipdr_flow_p20261106 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_dst_domain_session_start_idx ON public.ipdr_flow_p20261106 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_dst_ip_session_start_idx ON public.ipdr_flow_p20261106 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261106_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_imei_session_start_idx ON public.ipdr_flow_p20261106 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_imsi_session_start_idx ON public.ipdr_flow_p20261106 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_ingest_batch_id_idx ON public.ipdr_flow_p20261106 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261106_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_msisdn_session_start_idx ON public.ipdr_flow_p20261106 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261106 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261106_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261106_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261106 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261107_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_dst_domain_idx ON public.ipdr_flow_p20261107 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_dst_domain_session_start_idx ON public.ipdr_flow_p20261107 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_dst_ip_session_start_idx ON public.ipdr_flow_p20261107 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261107_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_imei_session_start_idx ON public.ipdr_flow_p20261107 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_imsi_session_start_idx ON public.ipdr_flow_p20261107 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_ingest_batch_id_idx ON public.ipdr_flow_p20261107 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261107_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_msisdn_session_start_idx ON public.ipdr_flow_p20261107 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261107 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261107_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261107_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261107 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261108_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_dst_domain_idx ON public.ipdr_flow_p20261108 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_dst_domain_session_start_idx ON public.ipdr_flow_p20261108 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_dst_ip_session_start_idx ON public.ipdr_flow_p20261108 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261108_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_imei_session_start_idx ON public.ipdr_flow_p20261108 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_imsi_session_start_idx ON public.ipdr_flow_p20261108 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_ingest_batch_id_idx ON public.ipdr_flow_p20261108 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261108_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_msisdn_session_start_idx ON public.ipdr_flow_p20261108 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261108 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261108_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261108_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261108 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ipdr_flow_p20261109_dst_domain_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_dst_domain_idx ON public.ipdr_flow_p20261109 USING gin (dst_domain public.gin_trgm_ops) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_dst_domain_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_dst_domain_session_start_idx ON public.ipdr_flow_p20261109 USING btree (dst_domain, session_start) WHERE (dst_domain IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_dst_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_dst_ip_session_start_idx ON public.ipdr_flow_p20261109 USING btree (dst_ip, session_start);


--
-- Name: ipdr_flow_p20261109_imei_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_imei_session_start_idx ON public.ipdr_flow_p20261109 USING btree (imei, session_start) WHERE (imei IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_imsi_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_imsi_session_start_idx ON public.ipdr_flow_p20261109 USING btree (imsi, session_start) WHERE (imsi IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_ingest_batch_id_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_ingest_batch_id_idx ON public.ipdr_flow_p20261109 USING btree (ingest_batch_id);


--
-- Name: ipdr_flow_p20261109_msisdn_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_msisdn_session_start_idx ON public.ipdr_flow_p20261109 USING btree (msisdn, session_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_nat_public_ip_nat_public_port_session_s_idx ON public.ipdr_flow_p20261109 USING btree (nat_public_ip, nat_public_port, session_start) WHERE (nat_public_ip IS NOT NULL);


--
-- Name: ipdr_flow_p20261109_operator_id_subscriber_ip_session_start_idx; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ipdr_flow_p20261109_operator_id_subscriber_ip_session_start_idx ON public.ipdr_flow_p20261109 USING btree (operator_id, subscriber_ip, session_start);


--
-- Name: ix_aaa_session_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_aaa_session_imei ON public.aaa_session USING btree (imei, acct_start) WHERE (imei IS NOT NULL);


--
-- Name: ix_aaa_session_imsi; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_aaa_session_imsi ON public.aaa_session USING btree (imsi, acct_start) WHERE (imsi IS NOT NULL);


--
-- Name: ix_aaa_session_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_aaa_session_ingest_batch_id ON public.aaa_session USING btree (ingest_batch_id);


--
-- Name: ix_aaa_session_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_aaa_session_lookup ON public.aaa_session USING gist (framed_ip, session_period);


--
-- Name: ix_aaa_session_msisdn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_aaa_session_msisdn ON public.aaa_session USING btree (msisdn, acct_start) WHERE (msisdn IS NOT NULL);


--
-- Name: ix_anomaly_run_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_anomaly_run_id ON public.anomaly USING btree (run_id);


--
-- Name: ix_anomaly_status_detected_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_anomaly_status_detected_at ON public.anomaly USING btree (status, detected_at);


--
-- Name: ix_anomaly_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_anomaly_subject ON public.anomaly USING btree (subject_type, subject_value, window_start);


--
-- Name: ix_cdr_record_a_msisdn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_record_a_msisdn ON public.cdr_record USING btree (a_msisdn, start_time);


--
-- Name: ix_cdr_record_b_number; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_record_b_number ON public.cdr_record USING btree (b_number, start_time) WHERE (b_number IS NOT NULL);


--
-- Name: ix_cdr_record_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_record_imei ON public.cdr_record USING btree (imei, start_time) WHERE (imei IS NOT NULL);


--
-- Name: ix_cdr_record_imsi; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_record_imsi ON public.cdr_record USING btree (imsi, start_time) WHERE (imsi IS NOT NULL);


--
-- Name: ix_cdr_record_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_record_ingest_batch_id ON public.cdr_record USING btree (ingest_batch_id);


--
-- Name: ix_cell_site_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cell_site_ingest_batch_id ON public.cell_site USING btree (ingest_batch_id);


--
-- Name: ix_cell_site_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cell_site_lookup ON public.cell_site USING btree (operator_id, cell_id, ingest_time);


--
-- Name: ix_device_artefact_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_device_artefact_imei ON public.device_artefact USING btree (imei, observed_at) WHERE (imei IS NOT NULL);


--
-- Name: ix_device_artefact_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_device_artefact_ingest_batch_id ON public.device_artefact USING btree (ingest_batch_id);


--
-- Name: ix_device_artefact_msisdn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_device_artefact_msisdn ON public.device_artefact USING btree (msisdn, observed_at) WHERE (msisdn IS NOT NULL);


--
-- Name: ix_exports_case_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_exports_case_id ON public.exports USING btree (case_id, created_at);


--
-- Name: ix_flow_template_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_flow_template_lookup ON public.flow_template USING btree (operator_id, protocol, exporter_ip, domain_id, template_id, received_at);


--
-- Name: ix_geoip_range_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_geoip_range_lookup ON public.geoip_range USING gist (version_id, network inet_ops);


--
-- Name: ix_ingest_batches_operator_id_received_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ingest_batches_operator_id_received_at ON public.ingest_batches USING btree (operator_id, received_at);


--
-- Name: ix_ingest_rejects_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ingest_rejects_batch_id ON public.ingest_rejects USING btree (batch_id);


--
-- Name: ix_mfa_recovery_code_user_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_mfa_recovery_code_user_id ON public.mfa_recovery_code USING btree (user_id);


--
-- Name: ix_nat_translation_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_nat_translation_ingest_batch_id ON public.nat_translation USING btree (ingest_batch_id);


--
-- Name: ix_nat_translation_lookup; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_nat_translation_lookup ON public.nat_translation USING gist (public_ip, port_range, alloc_period);


--
-- Name: ix_nat_translation_private; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_nat_translation_private ON public.nat_translation USING btree (private_ip, alloc_start);


--
-- Name: ix_subscriber_profile_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_subscriber_profile_imei ON public.subscriber_profile USING btree (imei) WHERE (imei IS NOT NULL);


--
-- Name: ix_subscriber_profile_imsi; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_subscriber_profile_imsi ON public.subscriber_profile USING btree (imsi) WHERE (imsi IS NOT NULL);


--
-- Name: ix_subscriber_profile_ingest_batch_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_subscriber_profile_ingest_batch_id ON public.subscriber_profile USING btree (ingest_batch_id);


--
-- Name: ix_subscriber_profile_msisdn; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_subscriber_profile_msisdn ON public.subscriber_profile USING btree (msisdn) WHERE (msisdn IS NOT NULL);


--
-- Name: ix_ti_indicator_domain; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ti_indicator_domain ON public.ti_indicator USING btree (domain) WHERE (domain IS NOT NULL);


--
-- Name: ix_ti_indicator_ip_network; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ti_indicator_ip_network ON public.ti_indicator USING gist (ip_network inet_ops) WHERE (ip_network IS NOT NULL);


--
-- Name: ix_ti_indicator_snapshot_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ti_indicator_snapshot_id ON public.ti_indicator USING btree (snapshot_id);


--
-- Name: ix_ti_match_indicator_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ti_match_indicator_id ON public.ti_match USING btree (indicator_id);


--
-- Name: ix_ti_match_matched_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_ti_match_matched_at ON public.ti_match USING btree (matched_at);


--
-- Name: ix_unmask_grants_user_case; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_unmask_grants_user_case ON public.unmask_grants USING btree (user_id, case_id, expires_at);


--
-- Name: ix_user_role_role_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_user_role_role_id ON public.user_role USING btree (role_id);


--
-- Name: uq_anomaly_detection; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_anomaly_detection ON public.anomaly USING btree (detector, model_version, subject_type, subject_value, feature, window_start);


--
-- Name: uq_geoip_version_one_active; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_geoip_version_one_active ON public.geoip_version USING btree (source) WHERE is_active;


--
-- Name: uq_ingest_batches_data_kind_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_ingest_batches_data_kind_sha256 ON public.ingest_batches USING btree (data_kind, sha256) WHERE ((status)::text <> 'deleted'::text);


--
-- Name: ipdr_flow_default_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_default_dst_domain_idx;


--
-- Name: ipdr_flow_default_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_default_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_default_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_default_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_default_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_default_imei_session_start_idx;


--
-- Name: ipdr_flow_default_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_default_imsi_session_start_idx;


--
-- Name: ipdr_flow_default_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_default_ingest_batch_id_idx;


--
-- Name: ipdr_flow_default_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_default_msisdn_session_start_idx;


--
-- Name: ipdr_flow_default_nat_public_ip_nat_public_port_session_sta_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_default_nat_public_ip_nat_public_port_session_sta_idx;


--
-- Name: ipdr_flow_default_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_default_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_default_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_default_pkey;


--
-- Name: ipdr_flow_p20261027_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261027_dst_domain_idx;


--
-- Name: ipdr_flow_p20261027_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261027_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261027_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261027_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261027_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261027_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261027_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261027_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261027_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261027_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261027_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261027_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261027_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261027_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261027_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261027_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261027_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261027_pkey;


--
-- Name: ipdr_flow_p20261028_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261028_dst_domain_idx;


--
-- Name: ipdr_flow_p20261028_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261028_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261028_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261028_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261028_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261028_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261028_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261028_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261028_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261028_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261028_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261028_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261028_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261028_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261028_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261028_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261028_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261028_pkey;


--
-- Name: ipdr_flow_p20261029_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261029_dst_domain_idx;


--
-- Name: ipdr_flow_p20261029_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261029_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261029_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261029_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261029_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261029_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261029_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261029_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261029_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261029_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261029_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261029_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261029_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261029_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261029_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261029_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261029_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261029_pkey;


--
-- Name: ipdr_flow_p20261030_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261030_dst_domain_idx;


--
-- Name: ipdr_flow_p20261030_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261030_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261030_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261030_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261030_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261030_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261030_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261030_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261030_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261030_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261030_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261030_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261030_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261030_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261030_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261030_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261030_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261030_pkey;


--
-- Name: ipdr_flow_p20261031_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261031_dst_domain_idx;


--
-- Name: ipdr_flow_p20261031_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261031_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261031_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261031_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261031_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261031_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261031_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261031_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261031_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261031_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261031_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261031_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261031_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261031_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261031_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261031_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261031_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261031_pkey;


--
-- Name: ipdr_flow_p20261101_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261101_dst_domain_idx;


--
-- Name: ipdr_flow_p20261101_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261101_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261101_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261101_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261101_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261101_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261101_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261101_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261101_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261101_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261101_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261101_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261101_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261101_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261101_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261101_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261101_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261101_pkey;


--
-- Name: ipdr_flow_p20261102_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261102_dst_domain_idx;


--
-- Name: ipdr_flow_p20261102_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261102_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261102_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261102_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261102_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261102_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261102_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261102_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261102_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261102_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261102_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261102_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261102_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261102_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261102_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261102_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261102_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261102_pkey;


--
-- Name: ipdr_flow_p20261103_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261103_dst_domain_idx;


--
-- Name: ipdr_flow_p20261103_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261103_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261103_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261103_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261103_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261103_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261103_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261103_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261103_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261103_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261103_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261103_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261103_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261103_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261103_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261103_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261103_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261103_pkey;


--
-- Name: ipdr_flow_p20261104_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261104_dst_domain_idx;


--
-- Name: ipdr_flow_p20261104_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261104_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261104_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261104_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261104_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261104_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261104_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261104_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261104_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261104_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261104_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261104_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261104_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261104_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261104_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261104_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261104_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261104_pkey;


--
-- Name: ipdr_flow_p20261105_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261105_dst_domain_idx;


--
-- Name: ipdr_flow_p20261105_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261105_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261105_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261105_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261105_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261105_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261105_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261105_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261105_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261105_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261105_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261105_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261105_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261105_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261105_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261105_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261105_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261105_pkey;


--
-- Name: ipdr_flow_p20261106_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261106_dst_domain_idx;


--
-- Name: ipdr_flow_p20261106_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261106_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261106_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261106_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261106_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261106_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261106_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261106_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261106_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261106_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261106_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261106_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261106_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261106_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261106_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261106_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261106_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261106_pkey;


--
-- Name: ipdr_flow_p20261107_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261107_dst_domain_idx;


--
-- Name: ipdr_flow_p20261107_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261107_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261107_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261107_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261107_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261107_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261107_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261107_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261107_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261107_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261107_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261107_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261107_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261107_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261107_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261107_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261107_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261107_pkey;


--
-- Name: ipdr_flow_p20261108_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261108_dst_domain_idx;


--
-- Name: ipdr_flow_p20261108_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261108_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261108_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261108_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261108_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261108_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261108_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261108_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261108_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261108_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261108_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261108_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261108_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261108_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261108_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261108_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261108_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261108_pkey;


--
-- Name: ipdr_flow_p20261109_dst_domain_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain_trgm ATTACH PARTITION public.ipdr_flow_p20261109_dst_domain_idx;


--
-- Name: ipdr_flow_p20261109_dst_domain_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_domain ATTACH PARTITION public.ipdr_flow_p20261109_dst_domain_session_start_idx;


--
-- Name: ipdr_flow_p20261109_dst_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_dst_ip ATTACH PARTITION public.ipdr_flow_p20261109_dst_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261109_imei_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imei ATTACH PARTITION public.ipdr_flow_p20261109_imei_session_start_idx;


--
-- Name: ipdr_flow_p20261109_imsi_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_imsi ATTACH PARTITION public.ipdr_flow_p20261109_imsi_session_start_idx;


--
-- Name: ipdr_flow_p20261109_ingest_batch_id_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_ingest_batch_id ATTACH PARTITION public.ipdr_flow_p20261109_ingest_batch_id_idx;


--
-- Name: ipdr_flow_p20261109_msisdn_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_msisdn ATTACH PARTITION public.ipdr_flow_p20261109_msisdn_session_start_idx;


--
-- Name: ipdr_flow_p20261109_nat_public_ip_nat_public_port_session_s_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_nat_public ATTACH PARTITION public.ipdr_flow_p20261109_nat_public_ip_nat_public_port_session_s_idx;


--
-- Name: ipdr_flow_p20261109_operator_id_subscriber_ip_session_start_idx; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.ix_ipdr_flow_subscriber ATTACH PARTITION public.ipdr_flow_p20261109_operator_id_subscriber_ip_session_start_idx;


--
-- Name: ipdr_flow_p20261109_pkey; Type: INDEX ATTACH; Schema: public; Owner: -
--

ALTER INDEX public.pk_ipdr_flow ATTACH PARTITION public.ipdr_flow_p20261109_pkey;


--
-- Name: aaa_session trg_aaa_session_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_aaa_session_append_only BEFORE UPDATE ON public.aaa_session FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: audit_ledger trg_audit_ledger_no_modify; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_audit_ledger_no_modify BEFORE DELETE OR UPDATE ON public.audit_ledger FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('the audit ledger is append-only');


--
-- Name: audit_ledger trg_audit_ledger_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_audit_ledger_no_truncate BEFORE TRUNCATE ON public.audit_ledger FOR EACH STATEMENT EXECUTE FUNCTION public.ipdr_reject_modification('the audit ledger is append-only');


--
-- Name: cdr_record trg_cdr_record_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_cdr_record_append_only BEFORE UPDATE ON public.cdr_record FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: cell_site trg_cell_site_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_cell_site_append_only BEFORE UPDATE ON public.cell_site FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: device_artefact trg_device_artefact_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_device_artefact_append_only BEFORE UPDATE ON public.device_artefact FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: exports trg_exports_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_exports_append_only BEFORE UPDATE ON public.exports FOR EACH ROW EXECUTE FUNCTION public.ipdr_exports_guard();


--
-- Name: flow_template trg_flow_template_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_flow_template_append_only BEFORE UPDATE ON public.flow_template FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('templates are append-only; a changed template is a new row');


--
-- Name: ingest_batches trg_ingest_batches_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_ingest_batches_guard BEFORE DELETE OR UPDATE ON public.ingest_batches FOR EACH ROW EXECUTE FUNCTION public.ipdr_ingest_batches_guard();


--
-- Name: ingest_rejects trg_ingest_rejects_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_ingest_rejects_append_only BEFORE UPDATE ON public.ingest_rejects FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('rejects are append-only evidence of parsing');


--
-- Name: ipdr_flow trg_ipdr_flow_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_ipdr_flow_append_only BEFORE UPDATE ON public.ipdr_flow FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: nat_translation trg_nat_translation_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_nat_translation_append_only BEFORE UPDATE ON public.nat_translation FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: subscriber_profile trg_subscriber_profile_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_subscriber_profile_append_only BEFORE UPDATE ON public.subscriber_profile FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('evidence is append-only; insert a correcting row that sets supersedes');


--
-- Name: ti_indicator trg_ti_indicator_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_ti_indicator_guard BEFORE DELETE OR UPDATE ON public.ti_indicator FOR EACH ROW EXECUTE FUNCTION public.ipdr_ti_indicator_guard();


--
-- Name: ti_match trg_ti_match_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_ti_match_append_only BEFORE UPDATE ON public.ti_match FOR EACH ROW EXECUTE FUNCTION public.ipdr_reject_modification('matches are append-only');


--
-- Name: unmask_grants trg_unmask_grants_guard; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_unmask_grants_guard BEFORE DELETE OR UPDATE ON public.unmask_grants FOR EACH ROW EXECUTE FUNCTION public.ipdr_unmask_grants_guard();


--
-- Name: aaa_session fk_aaa_session_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.aaa_session
    ADD CONSTRAINT fk_aaa_session_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: aaa_session fk_aaa_session_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.aaa_session
    ADD CONSTRAINT fk_aaa_session_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: aaa_session fk_aaa_session_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.aaa_session
    ADD CONSTRAINT fk_aaa_session_supersedes FOREIGN KEY (supersedes) REFERENCES public.aaa_session(id);


--
-- Name: anomaly fk_anomaly_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly
    ADD CONSTRAINT fk_anomaly_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: anomaly fk_anomaly_run_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly
    ADD CONSTRAINT fk_anomaly_run_id FOREIGN KEY (run_id) REFERENCES public.anomaly_run(id);


--
-- Name: anomaly fk_anomaly_triaged_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.anomaly
    ADD CONSTRAINT fk_anomaly_triaged_by FOREIGN KEY (triaged_by) REFERENCES public.app_user(id);


--
-- Name: audit_ledger fk_audit_ledger_actor_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_ledger
    ADD CONSTRAINT fk_audit_ledger_actor_user_id FOREIGN KEY (actor_user_id) REFERENCES public.app_user(id);


--
-- Name: case_links fk_case_links_closed_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_closed_by FOREIGN KEY (closed_by) REFERENCES public.app_user(id);


--
-- Name: case_links fk_case_links_created_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_links
    ADD CONSTRAINT fk_case_links_created_by FOREIGN KEY (created_by) REFERENCES public.app_user(id);


--
-- Name: cdr_record fk_cdr_record_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_record
    ADD CONSTRAINT fk_cdr_record_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: cdr_record fk_cdr_record_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_record
    ADD CONSTRAINT fk_cdr_record_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: cdr_record fk_cdr_record_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_record
    ADD CONSTRAINT fk_cdr_record_supersedes FOREIGN KEY (supersedes) REFERENCES public.cdr_record(id);


--
-- Name: cell_site fk_cell_site_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cell_site
    ADD CONSTRAINT fk_cell_site_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: cell_site fk_cell_site_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cell_site
    ADD CONSTRAINT fk_cell_site_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: cell_site fk_cell_site_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cell_site
    ADD CONSTRAINT fk_cell_site_supersedes FOREIGN KEY (supersedes) REFERENCES public.cell_site(id);


--
-- Name: device_artefact fk_device_artefact_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_artefact
    ADD CONSTRAINT fk_device_artefact_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: device_artefact fk_device_artefact_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_artefact
    ADD CONSTRAINT fk_device_artefact_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: device_artefact fk_device_artefact_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.device_artefact
    ADD CONSTRAINT fk_device_artefact_supersedes FOREIGN KEY (supersedes) REFERENCES public.device_artefact(id);


--
-- Name: exports fk_exports_case_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exports
    ADD CONSTRAINT fk_exports_case_id FOREIGN KEY (case_id) REFERENCES public.case_links(id);


--
-- Name: exports fk_exports_created_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exports
    ADD CONSTRAINT fk_exports_created_by FOREIGN KEY (created_by) REFERENCES public.app_user(id);


--
-- Name: exports fk_exports_grant_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.exports
    ADD CONSTRAINT fk_exports_grant_id FOREIGN KEY (grant_id) REFERENCES public.unmask_grants(id);


--
-- Name: flow_template fk_flow_template_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_template
    ADD CONSTRAINT fk_flow_template_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: flow_template fk_flow_template_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.flow_template
    ADD CONSTRAINT fk_flow_template_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: geoip_range fk_geoip_range_version_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.geoip_range
    ADD CONSTRAINT fk_geoip_range_version_id FOREIGN KEY (version_id) REFERENCES public.geoip_version(id);


--
-- Name: ingest_batches fk_ingest_batches_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ingest_batches
    ADD CONSTRAINT fk_ingest_batches_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: ingest_rejects fk_ingest_rejects_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ingest_rejects
    ADD CONSTRAINT fk_ingest_rejects_batch_id FOREIGN KEY (batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: ipdr_flow fk_ipdr_flow_geoip_version_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.ipdr_flow
    ADD CONSTRAINT fk_ipdr_flow_geoip_version_id FOREIGN KEY (geoip_version_id) REFERENCES public.geoip_version(id);


--
-- Name: ipdr_flow fk_ipdr_flow_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.ipdr_flow
    ADD CONSTRAINT fk_ipdr_flow_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: ipdr_flow fk_ipdr_flow_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.ipdr_flow
    ADD CONSTRAINT fk_ipdr_flow_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: mfa_recovery_code fk_mfa_recovery_code_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.mfa_recovery_code
    ADD CONSTRAINT fk_mfa_recovery_code_user_id FOREIGN KEY (user_id) REFERENCES public.app_user(id);


--
-- Name: nat_translation fk_nat_translation_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nat_translation
    ADD CONSTRAINT fk_nat_translation_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: nat_translation fk_nat_translation_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nat_translation
    ADD CONSTRAINT fk_nat_translation_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: nat_translation fk_nat_translation_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.nat_translation
    ADD CONSTRAINT fk_nat_translation_supersedes FOREIGN KEY (supersedes) REFERENCES public.nat_translation(id);


--
-- Name: subscriber_profile fk_subscriber_profile_ingest_batch_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriber_profile
    ADD CONSTRAINT fk_subscriber_profile_ingest_batch_id FOREIGN KEY (ingest_batch_id) REFERENCES public.ingest_batches(id);


--
-- Name: subscriber_profile fk_subscriber_profile_operator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriber_profile
    ADD CONSTRAINT fk_subscriber_profile_operator_id FOREIGN KEY (operator_id) REFERENCES public.operators(id);


--
-- Name: subscriber_profile fk_subscriber_profile_supersedes; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.subscriber_profile
    ADD CONSTRAINT fk_subscriber_profile_supersedes FOREIGN KEY (supersedes) REFERENCES public.subscriber_profile(id);


--
-- Name: ti_indicator fk_ti_indicator_snapshot_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_indicator
    ADD CONSTRAINT fk_ti_indicator_snapshot_id FOREIGN KEY (snapshot_id) REFERENCES public.ti_feed_snapshot(id);


--
-- Name: ti_match fk_ti_match_flow; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_match
    ADD CONSTRAINT fk_ti_match_flow FOREIGN KEY (event_id, session_start) REFERENCES public.ipdr_flow(event_id, session_start);


--
-- Name: ti_match fk_ti_match_indicator_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.ti_match
    ADD CONSTRAINT fk_ti_match_indicator_id FOREIGN KEY (indicator_id) REFERENCES public.ti_indicator(id);


--
-- Name: unmask_grants fk_unmask_grants_approved_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unmask_grants
    ADD CONSTRAINT fk_unmask_grants_approved_by FOREIGN KEY (approved_by) REFERENCES public.app_user(id);


--
-- Name: unmask_grants fk_unmask_grants_case_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unmask_grants
    ADD CONSTRAINT fk_unmask_grants_case_id FOREIGN KEY (case_id) REFERENCES public.case_links(id);


--
-- Name: unmask_grants fk_unmask_grants_revoked_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unmask_grants
    ADD CONSTRAINT fk_unmask_grants_revoked_by FOREIGN KEY (revoked_by) REFERENCES public.app_user(id);


--
-- Name: unmask_grants fk_unmask_grants_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.unmask_grants
    ADD CONSTRAINT fk_unmask_grants_user_id FOREIGN KEY (user_id) REFERENCES public.app_user(id);


--
-- Name: user_role fk_user_role_granted_by; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_role
    ADD CONSTRAINT fk_user_role_granted_by FOREIGN KEY (granted_by) REFERENCES public.app_user(id);


--
-- Name: user_role fk_user_role_role_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_role
    ADD CONSTRAINT fk_user_role_role_id FOREIGN KEY (role_id) REFERENCES public.app_role(id) ON DELETE RESTRICT;


--
-- Name: user_role fk_user_role_user_id; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.user_role
    ADD CONSTRAINT fk_user_role_user_id FOREIGN KEY (user_id) REFERENCES public.app_user(id) ON DELETE CASCADE;


--
-- PostgreSQL database dump complete
--


