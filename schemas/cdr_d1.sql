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
-- Name: cdr_contract; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA cdr_contract;


--
-- Name: custody_events_reject_modification(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.custody_events_reject_modification() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'custody_events is append-only: % is not allowed', TG_OP
        USING ERRCODE = '23001';
END;
$$;


--
-- Name: source_files_protect_evidence(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.source_files_protect_evidence() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP IN ('DELETE', 'TRUNCATE') THEN
        RAISE EXCEPTION 'source_files rows are evidence: % is not allowed', TG_OP
            USING ERRCODE = '23001';
    END IF;
    IF NEW.import_id IS DISTINCT FROM OLD.import_id
        OR NEW.case_id IS DISTINCT FROM OLD.case_id
        OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
        OR NEW.file_format IS DISTINCT FROM OLD.file_format
        OR NEW.size_bytes IS DISTINCT FROM OLD.size_bytes
        OR NEW.sha256 IS DISTINCT FROM OLD.sha256
        OR NEW.storage_key IS DISTINCT FROM OLD.storage_key
        OR NEW.received_at IS DISTINCT FROM OLD.received_at
        OR NEW.received_by IS DISTINCT FROM OLD.received_by THEN
        RAISE EXCEPTION 'source_files evidence columns are immutable'
            USING ERRCODE = '23001';
    END IF;
    RETURN NEW;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: cdr_records; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.cdr_records (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    source_file_id uuid NOT NULL,
    source_row_number integer NOT NULL,
    source_values jsonb NOT NULL,
    record_fingerprint text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    record_id text,
    case_id text NOT NULL,
    import_id uuid NOT NULL,
    a_party text,
    b_party text,
    "timestamp" timestamp without time zone,
    duration_seconds integer,
    call_type text,
    imei text,
    imsi text,
    tower_id text,
    lac text,
    operator text,
    network_type text,
    source_file text,
    timestamp_utc timestamp with time zone,
    timestamp_utc_offset_minutes integer,
    timestamp_tz_source text,
    call_direction text,
    service_type text,
    date_range_status text,
    network_generation text,
    timestamp_timezone text,
    a_party_canonical text,
    b_party_canonical text,
    msisdn_rule_version text,
    CONSTRAINT ck_cdr_records_a_party_canonical CHECK (((a_party_canonical IS NULL) OR ((msisdn_rule_version = 'np-msisdn.v1'::text) AND (a_party_canonical ~ '^9779[0-9]{9}$'::text)) OR ((msisdn_rule_version = 'in-msisdn.v1'::text) AND (a_party_canonical ~ '^91[6-9][0-9]{9}$'::text)))),
    CONSTRAINT ck_cdr_records_b_party_canonical CHECK (((b_party_canonical IS NULL) OR ((msisdn_rule_version = 'np-msisdn.v1'::text) AND (b_party_canonical ~ '^9779[0-9]{9}$'::text)) OR ((msisdn_rule_version = 'in-msisdn.v1'::text) AND (b_party_canonical ~ '^91[6-9][0-9]{9}$'::text)))),
    CONSTRAINT ck_cdr_records_call_direction CHECK ((call_direction = ANY (ARRAY['incoming'::text, 'outgoing'::text]))),
    CONSTRAINT ck_cdr_records_date_range_status CHECK ((date_range_status = ANY (ARRAY['in_range'::text, 'out_of_range'::text, 'not_evaluated'::text]))),
    CONSTRAINT ck_cdr_records_duration_seconds_non_negative CHECK ((duration_seconds >= 0)),
    CONSTRAINT ck_cdr_records_msisdn_canonical_has_rule CHECK ((((a_party_canonical IS NULL) AND (b_party_canonical IS NULL)) OR (msisdn_rule_version IS NOT NULL))),
    CONSTRAINT ck_cdr_records_msisdn_rule_version CHECK ((msisdn_rule_version = ANY (ARRAY['np-msisdn.v1'::text, 'in-msisdn.v1'::text]))),
    CONSTRAINT ck_cdr_records_network_generation CHECK ((network_generation = ANY (ARRAY['2G'::text, '3G'::text, '4G'::text, '5G'::text]))),
    CONSTRAINT ck_cdr_records_record_fingerprint_format CHECK ((record_fingerprint ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_cdr_records_service_type CHECK ((service_type = ANY (ARRAY['voice'::text, 'sms'::text, 'data'::text]))),
    CONSTRAINT ck_cdr_records_source_row_number_positive CHECK ((source_row_number >= 1)),
    CONSTRAINT ck_cdr_records_source_values_is_object CHECK ((jsonb_typeof(source_values) = 'object'::text)),
    CONSTRAINT ck_cdr_records_timestamp_tz_source CHECK ((timestamp_tz_source = ANY (ARRAY['source_offset'::text, 'import_timezone'::text]))),
    CONSTRAINT ck_cdr_records_timestamp_utc_has_source CHECK (((timestamp_utc IS NULL) = (timestamp_tz_source IS NULL)))
);


--
-- Name: cdr_records_v1; Type: VIEW; Schema: cdr_contract; Owner: -
--

CREATE VIEW cdr_contract.cdr_records_v1 AS
 SELECT 'c01.v1'::text AS schema_version,
    id AS record_id,
    record_id AS source_record_ref,
    case_id,
    import_id,
    source_file_id,
    source_row_number,
    source_file AS source_file_name,
    record_fingerprint,
    created_at AS ingested_at,
    timestamp_utc AS event_start_utc,
    "timestamp" AS event_start_local,
    timestamp_utc_offset_minutes AS event_start_offset_minutes,
    timestamp_tz_source AS event_start_tz_source,
        CASE
            WHEN ((timestamp_utc IS NOT NULL) AND (duration_seconds IS NOT NULL)) THEN (timestamp_utc + make_interval(secs => (duration_seconds)::double precision))
            ELSE NULL::timestamp with time zone
        END AS event_end_utc,
    duration_seconds,
    call_type AS call_type_raw,
    call_direction AS direction,
    service_type,
    a_party_canonical AS a_party,
    b_party_canonical AS b_party,
    a_party AS a_party_raw,
    b_party AS b_party_raw,
    msisdn_rule_version,
    imei,
    imsi,
    tower_id AS cell_raw,
    lac AS area_code_raw,
    NULL::text AS mcc,
    NULL::text AS mnc,
    network_type AS network_type_raw,
    network_generation,
    operator AS operator_raw,
    NULL::text AS cell_attribution,
    COALESCE(date_range_status, 'not_evaluated'::text) AS date_range_status
   FROM public.cdr_records r;


--
-- Name: VIEW cdr_records_v1; Type: COMMENT; Schema: cdr_contract; Owner: -
--

COMMENT ON VIEW cdr_contract.cdr_records_v1 IS 'c01.v1 read-only projection of Developer 1 cdr_records for Developer 2/3. Compute only with event_start_utc; exclude date_range_status = out_of_range unless asked.';


--
-- Name: custody_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.custody_events (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    source_file_id uuid NOT NULL,
    case_id text NOT NULL,
    import_id uuid,
    sequence_number integer NOT NULL,
    event_type text NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    actor_type text NOT NULL,
    actor_id text,
    sha256_observed text,
    details jsonb,
    previous_event_hash text,
    event_hash text NOT NULL,
    CONSTRAINT ck_custody_events_actor_type CHECK ((actor_type = ANY (ARRAY['user'::text, 'system'::text]))),
    CONSTRAINT ck_custody_events_event_hash_format CHECK ((event_hash ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_custody_events_event_type CHECK ((event_type = ANY (ARRAY['received'::text, 'hash_computed'::text, 'stored'::text, 'processing_started'::text, 'processing_completed'::text, 'processing_failed'::text, 'integrity_verified'::text, 'integrity_failed'::text]))),
    CONSTRAINT ck_custody_events_previous_event_hash_format CHECK ((previous_event_hash ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_custody_events_previous_hash_iff_not_first CHECK (((sequence_number = 1) = (previous_event_hash IS NULL))),
    CONSTRAINT ck_custody_events_sequence_number_positive CHECK ((sequence_number >= 1)),
    CONSTRAINT ck_custody_events_sha256_observed_format CHECK ((sha256_observed ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: custody_events_v1; Type: VIEW; Schema: cdr_contract; Owner: -
--

CREATE VIEW cdr_contract.custody_events_v1 AS
 SELECT 'c06.v1'::text AS schema_version,
    id AS event_id,
    source_file_id,
    case_id,
    import_id,
    sequence_number,
    event_type,
    occurred_at,
    actor_type,
    actor_id,
    sha256_observed,
    previous_event_hash,
    event_hash,
    jsonb_strip_nulls(jsonb_build_object('algorithm', (details -> 'algorithm'::text), 'size_bytes', (details -> 'size_bytes'::text), 'status', (details -> 'status'::text), 'attempt', (details -> 'attempt'::text), 'parser', (details -> 'parser'::text), 'warnings', (details -> 'warnings'::text), 'total_rows', (details -> 'total_rows'::text), 'accepted_rows', (details -> 'accepted_rows'::text), 'rejected_rows', (details -> 'rejected_rows'::text), 'duplicate_rows', (details -> 'duplicate_rows'::text), 'file_format', (details -> 'file_format'::text), 'format_source', (details -> 'format_source'::text), 'storage_backend', (details -> 'storage_backend'::text))) AS details_public
   FROM public.custody_events e;


--
-- Name: VIEW custody_events_v1; Type: COMMENT; Schema: cdr_contract; Owner: -
--

COMMENT ON VIEW cdr_contract.custody_events_v1 IS 'c06.v1 read-only custody chain for Developer 3; details_public is an allow-list';


--
-- Name: source_files; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.source_files (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    import_id uuid NOT NULL,
    case_id text NOT NULL,
    original_filename text NOT NULL,
    file_format text NOT NULL,
    declared_media_type text,
    detected_media_type text,
    size_bytes bigint NOT NULL,
    sha256 text NOT NULL,
    storage_key text NOT NULL,
    received_at timestamp with time zone DEFAULT now() NOT NULL,
    received_by text,
    status text DEFAULT 'received'::text NOT NULL,
    parse_options jsonb,
    source_timezone text,
    total_rows integer DEFAULT 0 NOT NULL,
    accepted_rows integer DEFAULT 0 NOT NULL,
    rejected_rows integer DEFAULT 0 NOT NULL,
    duplicate_rows integer DEFAULT 0 NOT NULL,
    duplicate_of_file_id uuid,
    error_code text,
    error_message text,
    processing_started_at timestamp with time zone,
    processing_completed_at timestamp with time zone,
    declared_operator text,
    CONSTRAINT ck_source_files_counts_non_negative CHECK (((total_rows >= 0) AND (accepted_rows >= 0) AND (rejected_rows >= 0) AND (duplicate_rows >= 0))),
    CONSTRAINT ck_source_files_file_format CHECK ((file_format = ANY (ARRAY['csv'::text, 'xls'::text, 'xlsx'::text, 'xml'::text, 'asn1'::text, 'ipdr'::text]))),
    CONSTRAINT ck_source_files_not_duplicate_of_self CHECK ((duplicate_of_file_id <> id)),
    CONSTRAINT ck_source_files_processing_completed_after_started CHECK ((processing_completed_at >= processing_started_at)),
    CONSTRAINT ck_source_files_sha256_format CHECK ((sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_source_files_size_bytes_positive CHECK ((size_bytes > 0)),
    CONSTRAINT ck_source_files_status CHECK ((status = ANY (ARRAY['received'::text, 'processing'::text, 'completed'::text, 'completed_with_errors'::text, 'failed'::text, 'rejected'::text])))
);


--
-- Name: source_files_v1; Type: VIEW; Schema: cdr_contract; Owner: -
--

CREATE VIEW cdr_contract.source_files_v1 AS
 SELECT 'c04.v1'::text AS schema_version,
    id AS evidence_id,
    case_id,
    import_id,
    original_filename,
    sha256 AS recorded_sha256,
    'sha-256'::text AS hash_algorithm,
    size_bytes,
    received_at,
    COALESCE(detected_media_type, declared_media_type) AS media_type,
    status,
    total_rows
   FROM public.source_files f;


--
-- Name: VIEW source_files_v1; Type: COMMENT; Schema: cdr_contract; Owner: -
--

COMMENT ON VIEW cdr_contract.source_files_v1 IS 'c04.v1 read-only evidence metadata for Developer 3';


--
-- Name: alembic_version; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: case_access; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_access (
    case_id text NOT NULL,
    subject text NOT NULL,
    granted_by text NOT NULL,
    granted_at timestamp with time zone DEFAULT now() NOT NULL
);


--
-- Name: case_registry; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.case_registry (
    case_id text NOT NULL,
    created_by text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_case_registry_format CHECK (((case_id = btrim(case_id)) AND ((length(case_id) >= 1) AND (length(case_id) <= 200))))
);


--
-- Name: duplicate_detections; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.duplicate_detections (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    case_id text NOT NULL,
    import_id uuid NOT NULL,
    source_file_id uuid NOT NULL,
    duplicate_type text NOT NULL,
    source_row_number integer,
    cdr_record_id uuid,
    matched_source_file_id uuid,
    matched_cdr_record_id uuid,
    match_basis text NOT NULL,
    match_value text NOT NULL,
    action_taken text NOT NULL,
    detected_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_duplicate_detections_action_taken CHECK ((action_taken = ANY (ARRAY['flagged'::text, 'skipped'::text]))),
    CONSTRAINT ck_duplicate_detections_duplicate_type CHECK ((duplicate_type = ANY (ARRAY['file'::text, 'record'::text]))),
    CONSTRAINT ck_duplicate_detections_file_duplicate_shape CHECK (((duplicate_type <> 'file'::text) OR ((match_basis = 'sha256'::text) AND (matched_source_file_id IS NOT NULL) AND (source_row_number IS NULL) AND (cdr_record_id IS NULL) AND (matched_cdr_record_id IS NULL)))),
    CONSTRAINT ck_duplicate_detections_match_basis CHECK ((match_basis = ANY (ARRAY['sha256'::text, 'record_fingerprint'::text]))),
    CONSTRAINT ck_duplicate_detections_match_value_format CHECK ((match_value ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_duplicate_detections_record_duplicate_shape CHECK (((duplicate_type <> 'record'::text) OR ((match_basis = 'record_fingerprint'::text) AND (source_row_number IS NOT NULL) AND (matched_cdr_record_id IS NOT NULL)))),
    CONSTRAINT ck_duplicate_detections_source_row_number_positive CHECK ((source_row_number >= 1))
);


--
-- Name: import_batches; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.import_batches (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    case_id text NOT NULL,
    status text DEFAULT 'pending'::text NOT NULL,
    file_count integer DEFAULT 0 NOT NULL,
    total_rows integer DEFAULT 0 NOT NULL,
    accepted_rows integer DEFAULT 0 NOT NULL,
    rejected_rows integer DEFAULT 0 NOT NULL,
    duplicate_rows integer DEFAULT 0 NOT NULL,
    created_by text,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    started_at timestamp with time zone,
    completed_at timestamp with time zone,
    notes text,
    operator text,
    format_override text,
    source_timezone text,
    date_from date,
    date_to date,
    date_range_mode text,
    CONSTRAINT ck_import_batches_completed_after_started CHECK ((completed_at >= started_at)),
    CONSTRAINT ck_import_batches_counts_non_negative CHECK (((file_count >= 0) AND (total_rows >= 0) AND (accepted_rows >= 0) AND (rejected_rows >= 0) AND (duplicate_rows >= 0))),
    CONSTRAINT ck_import_batches_date_range_mode CHECK ((date_range_mode = ANY (ARRAY['flag'::text, 'exclude'::text]))),
    CONSTRAINT ck_import_batches_date_range_order CHECK ((date_from <= date_to)),
    CONSTRAINT ck_import_batches_format_override CHECK ((format_override = ANY (ARRAY['csv'::text, 'xls'::text, 'xlsx'::text, 'xml'::text, 'asn1'::text, 'ipdr'::text]))),
    CONSTRAINT ck_import_batches_status CHECK ((status = ANY (ARRAY['pending'::text, 'processing'::text, 'completed'::text, 'completed_with_errors'::text, 'failed'::text])))
);


--
-- Name: record_identities; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.record_identities (
    case_id text NOT NULL,
    record_fingerprint text NOT NULL,
    cdr_record_id uuid NOT NULL,
    import_id uuid NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_record_identities_record_fingerprint_format CHECK ((record_fingerprint ~ '^[0-9a-f]{64}$'::text))
);


--
-- Name: validation_errors; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.validation_errors (
    id uuid DEFAULT gen_random_uuid() NOT NULL,
    case_id text NOT NULL,
    import_id uuid NOT NULL,
    source_file_id uuid NOT NULL,
    source_row_number integer,
    cdr_record_id uuid,
    field_name text,
    source_column text,
    source_value text,
    error_code text NOT NULL,
    severity text NOT NULL,
    message text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_validation_errors_accepted_record_only_warnings CHECK (((cdr_record_id IS NULL) OR (severity = 'warning'::text))),
    CONSTRAINT ck_validation_errors_severity CHECK ((severity = ANY (ARRAY['error'::text, 'warning'::text]))),
    CONSTRAINT ck_validation_errors_source_row_number_positive CHECK ((source_row_number >= 1))
);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: cdr_records ck_cdr_records_timestamp_timezone_matches_source; Type: CHECK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE public.cdr_records
    ADD CONSTRAINT ck_cdr_records_timestamp_timezone_matches_source CHECK (((timestamp_timezone IS NOT NULL) = (NOT (timestamp_tz_source IS DISTINCT FROM 'import_timezone'::text)))) NOT VALID;


--
-- Name: case_access pk_case_access; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access
    ADD CONSTRAINT pk_case_access PRIMARY KEY (case_id, subject);


--
-- Name: case_registry pk_case_registry; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_registry
    ADD CONSTRAINT pk_case_registry PRIMARY KEY (case_id);


--
-- Name: cdr_records pk_cdr_records; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_records
    ADD CONSTRAINT pk_cdr_records PRIMARY KEY (id);


--
-- Name: custody_events pk_custody_events; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custody_events
    ADD CONSTRAINT pk_custody_events PRIMARY KEY (id);


--
-- Name: duplicate_detections pk_duplicate_detections; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.duplicate_detections
    ADD CONSTRAINT pk_duplicate_detections PRIMARY KEY (id);


--
-- Name: import_batches pk_import_batches; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_batches
    ADD CONSTRAINT pk_import_batches PRIMARY KEY (id);


--
-- Name: record_identities pk_record_identities; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_identities
    ADD CONSTRAINT pk_record_identities PRIMARY KEY (case_id, record_fingerprint);


--
-- Name: source_files pk_source_files; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT pk_source_files PRIMARY KEY (id);


--
-- Name: validation_errors pk_validation_errors; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.validation_errors
    ADD CONSTRAINT pk_validation_errors PRIMARY KEY (id);


--
-- Name: cdr_records uq_cdr_records_source_file_id_source_row_number; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_records
    ADD CONSTRAINT uq_cdr_records_source_file_id_source_row_number UNIQUE (source_file_id, source_row_number);


--
-- Name: custody_events uq_custody_events_source_file_id_sequence_number; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custody_events
    ADD CONSTRAINT uq_custody_events_source_file_id_sequence_number UNIQUE (source_file_id, sequence_number);


--
-- Name: import_batches uq_import_batches_id_case_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.import_batches
    ADD CONSTRAINT uq_import_batches_id_case_id UNIQUE (id, case_id);


--
-- Name: record_identities uq_record_identities_cdr_record_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_identities
    ADD CONSTRAINT uq_record_identities_cdr_record_id UNIQUE (cdr_record_id);


--
-- Name: source_files uq_source_files_id_case_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT uq_source_files_id_case_id UNIQUE (id, case_id);


--
-- Name: source_files uq_source_files_id_import_id_case_id; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT uq_source_files_id_import_id_case_id UNIQUE (id, import_id, case_id);


--
-- Name: source_files uq_source_files_storage_key; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT uq_source_files_storage_key UNIQUE (storage_key);


--
-- Name: ix_case_access_subject; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_case_access_subject ON public.case_access USING btree (subject);


--
-- Name: ix_cdr_records_case_id_a_party; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_a_party ON public.cdr_records USING btree (case_id, a_party);


--
-- Name: ix_cdr_records_case_id_a_party_canonical; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_a_party_canonical ON public.cdr_records USING btree (case_id, a_party_canonical);


--
-- Name: ix_cdr_records_case_id_b_party; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_b_party ON public.cdr_records USING btree (case_id, b_party);


--
-- Name: ix_cdr_records_case_id_b_party_canonical; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_b_party_canonical ON public.cdr_records USING btree (case_id, b_party_canonical);


--
-- Name: ix_cdr_records_case_id_imei; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_imei ON public.cdr_records USING btree (case_id, imei);


--
-- Name: ix_cdr_records_case_id_imsi; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_imsi ON public.cdr_records USING btree (case_id, imsi);


--
-- Name: ix_cdr_records_case_id_record_fingerprint; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_record_fingerprint ON public.cdr_records USING btree (case_id, record_fingerprint);


--
-- Name: ix_cdr_records_case_id_timestamp; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_timestamp ON public.cdr_records USING btree (case_id, "timestamp");


--
-- Name: ix_cdr_records_case_id_timestamp_utc; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_timestamp_utc ON public.cdr_records USING btree (case_id, timestamp_utc);


--
-- Name: ix_cdr_records_case_id_tower_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_case_id_tower_id ON public.cdr_records USING btree (case_id, tower_id);


--
-- Name: ix_cdr_records_import_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_cdr_records_import_id ON public.cdr_records USING btree (import_id);


--
-- Name: ix_custody_events_case_id_occurred_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_custody_events_case_id_occurred_at ON public.custody_events USING btree (case_id, occurred_at);


--
-- Name: ix_duplicate_detections_import_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_duplicate_detections_import_id ON public.duplicate_detections USING btree (import_id);


--
-- Name: ix_duplicate_detections_matched_cdr_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_duplicate_detections_matched_cdr_record_id ON public.duplicate_detections USING btree (matched_cdr_record_id);


--
-- Name: ix_duplicate_detections_matched_source_file_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_duplicate_detections_matched_source_file_id ON public.duplicate_detections USING btree (matched_source_file_id);


--
-- Name: ix_duplicate_detections_source_file_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_duplicate_detections_source_file_id ON public.duplicate_detections USING btree (source_file_id);


--
-- Name: ix_import_batches_case_id_created_at; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_batches_case_id_created_at ON public.import_batches USING btree (case_id, created_at);


--
-- Name: ix_import_batches_operator; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_batches_operator ON public.import_batches USING btree (operator);


--
-- Name: ix_import_batches_status; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_import_batches_status ON public.import_batches USING btree (status);


--
-- Name: ix_source_files_case_id_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_source_files_case_id_sha256 ON public.source_files USING btree (case_id, sha256);


--
-- Name: ix_source_files_import_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_source_files_import_id ON public.source_files USING btree (import_id);


--
-- Name: ix_source_files_sha256; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_source_files_sha256 ON public.source_files USING btree (sha256);


--
-- Name: ix_validation_errors_cdr_record_id; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_validation_errors_cdr_record_id ON public.validation_errors USING btree (cdr_record_id);


--
-- Name: ix_validation_errors_import_id_error_code; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_validation_errors_import_id_error_code ON public.validation_errors USING btree (import_id, error_code);


--
-- Name: ix_validation_errors_source_file_id_source_row_number; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX ix_validation_errors_source_file_id_source_row_number ON public.validation_errors USING btree (source_file_id, source_row_number);


--
-- Name: uq_case_registry_case_id_lower; Type: INDEX; Schema: public; Owner: -
--

CREATE UNIQUE INDEX uq_case_registry_case_id_lower ON public.case_registry USING btree (lower(case_id));


--
-- Name: custody_events trg_custody_events_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_custody_events_append_only BEFORE DELETE OR UPDATE ON public.custody_events FOR EACH ROW EXECUTE FUNCTION public.custody_events_reject_modification();


--
-- Name: custody_events trg_custody_events_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_custody_events_no_truncate BEFORE TRUNCATE ON public.custody_events FOR EACH STATEMENT EXECUTE FUNCTION public.custody_events_reject_modification();


--
-- Name: source_files trg_source_files_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_source_files_no_truncate BEFORE TRUNCATE ON public.source_files FOR EACH STATEMENT EXECUTE FUNCTION public.source_files_protect_evidence();


--
-- Name: source_files trg_source_files_protect_evidence; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_source_files_protect_evidence BEFORE DELETE OR UPDATE ON public.source_files FOR EACH ROW EXECUTE FUNCTION public.source_files_protect_evidence();


--
-- Name: case_access fk_case_access_case_id_case_registry; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.case_access
    ADD CONSTRAINT fk_case_access_case_id_case_registry FOREIGN KEY (case_id) REFERENCES public.case_registry(case_id) ON DELETE RESTRICT;


--
-- Name: cdr_records fk_cdr_records_source_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.cdr_records
    ADD CONSTRAINT fk_cdr_records_source_file_id_source_files FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES public.source_files(id, import_id, case_id) ON DELETE RESTRICT;


--
-- Name: custody_events fk_custody_events_import_id_import_batches; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custody_events
    ADD CONSTRAINT fk_custody_events_import_id_import_batches FOREIGN KEY (import_id, case_id) REFERENCES public.import_batches(id, case_id) ON DELETE RESTRICT;


--
-- Name: custody_events fk_custody_events_source_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.custody_events
    ADD CONSTRAINT fk_custody_events_source_file_id_source_files FOREIGN KEY (source_file_id, case_id) REFERENCES public.source_files(id, case_id) ON DELETE RESTRICT;


--
-- Name: duplicate_detections fk_duplicate_detections_cdr_record_id_cdr_records; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.duplicate_detections
    ADD CONSTRAINT fk_duplicate_detections_cdr_record_id_cdr_records FOREIGN KEY (cdr_record_id) REFERENCES public.cdr_records(id) ON DELETE RESTRICT;


--
-- Name: duplicate_detections fk_duplicate_detections_matched_cdr_record_id_cdr_records; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.duplicate_detections
    ADD CONSTRAINT fk_duplicate_detections_matched_cdr_record_id_cdr_records FOREIGN KEY (matched_cdr_record_id) REFERENCES public.cdr_records(id) ON DELETE RESTRICT;


--
-- Name: duplicate_detections fk_duplicate_detections_matched_source_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.duplicate_detections
    ADD CONSTRAINT fk_duplicate_detections_matched_source_file_id_source_files FOREIGN KEY (matched_source_file_id) REFERENCES public.source_files(id) ON DELETE RESTRICT;


--
-- Name: duplicate_detections fk_duplicate_detections_source_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.duplicate_detections
    ADD CONSTRAINT fk_duplicate_detections_source_file_id_source_files FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES public.source_files(id, import_id, case_id) ON DELETE RESTRICT;


--
-- Name: record_identities fk_record_identities_cdr_record_id_cdr_records; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.record_identities
    ADD CONSTRAINT fk_record_identities_cdr_record_id_cdr_records FOREIGN KEY (cdr_record_id) REFERENCES public.cdr_records(id) ON DELETE RESTRICT DEFERRABLE INITIALLY DEFERRED;


--
-- Name: source_files fk_source_files_duplicate_of_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT fk_source_files_duplicate_of_file_id_source_files FOREIGN KEY (duplicate_of_file_id) REFERENCES public.source_files(id) ON DELETE RESTRICT;


--
-- Name: source_files fk_source_files_import_id_import_batches; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.source_files
    ADD CONSTRAINT fk_source_files_import_id_import_batches FOREIGN KEY (import_id, case_id) REFERENCES public.import_batches(id, case_id) ON DELETE RESTRICT;


--
-- Name: validation_errors fk_validation_errors_cdr_record_id_cdr_records; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.validation_errors
    ADD CONSTRAINT fk_validation_errors_cdr_record_id_cdr_records FOREIGN KEY (cdr_record_id) REFERENCES public.cdr_records(id) ON DELETE RESTRICT;


--
-- Name: validation_errors fk_validation_errors_source_file_id_source_files; Type: FK CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.validation_errors
    ADD CONSTRAINT fk_validation_errors_source_file_id_source_files FOREIGN KEY (source_file_id, import_id, case_id) REFERENCES public.source_files(id, import_id, case_id) ON DELETE RESTRICT;


--
-- PostgreSQL database dump complete
--


