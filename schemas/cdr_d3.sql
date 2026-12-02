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
-- Name: cdr_d3; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA cdr_d3;


--
-- Name: btree_gist; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA cdr_d3;


--
-- Name: EXTENSION btree_gist; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION btree_gist IS 'support for indexing common datatypes in GiST';


--
-- Name: postgis; Type: EXTENSION; Schema: -; Owner: -
--

CREATE EXTENSION IF NOT EXISTS postgis WITH SCHEMA public;


--
-- Name: EXTENSION postgis; Type: COMMENT; Schema: -; Owner: -
--

COMMENT ON EXTENSION postgis IS 'PostGIS geometry and geography spatial types and functions';


--
-- Name: analyst_note_insert_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.analyst_note_insert_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.created_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: cell_tower_verification_log_writer(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.cell_tower_verification_log_writer() RETURNS trigger
    LANGUAGE plpgsql SECURITY DEFINER
    SET search_path TO 'pg_catalog'
    AS $$
BEGIN
    IF NEW.verification_status IS DISTINCT FROM OLD.verification_status
       OR NEW.verified_by IS DISTINCT FROM OLD.verified_by
       OR NEW.verification_note IS DISTINCT FROM OLD.verification_note THEN
        INSERT INTO cdr_d3.cell_tower_verification_log
            (tower_version_id, old_status, new_status, note, actor)
        VALUES (NEW.tower_version_id, OLD.verification_status, NEW.verification_status,
                NEW.verification_note, NEW.verified_by);
    END IF;
    RETURN NULL;
END;
$$;


--
-- Name: cell_tower_version_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.cell_tower_version_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    mutable text[] := ARRAY['valid_to', 'validity', 'verification_status', 'verified_by',
                            'verified_at', 'verification_note'];
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower versions cannot be deleted (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF (to_jsonb(NEW) - mutable) IS DISTINCT FROM (to_jsonb(OLD) - mutable) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower version columns are write-once (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF NEW.valid_to IS DISTINCT FROM OLD.valid_to AND OLD.valid_to IS NOT NULL THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: valid_to can be set only once (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF NEW.verification_status IS DISTINCT FROM OLD.verification_status
       OR NEW.verified_by IS DISTINCT FROM OLD.verified_by
       OR NEW.verification_note IS DISTINCT FROM OLD.verification_note
       OR NEW.verified_at IS DISTINCT FROM OLD.verified_at THEN
        IF NEW.verified_by IS NULL THEN
            RAISE EXCEPTION 'D3_VERIFICATION: a verification change needs an actor';
        END IF;
        -- The log writer records status, actor and note changes; a change of verified_at
        -- alone would not be logged, so it is refused (no silent verification changes).
        IF NEW.verification_status IS NOT DISTINCT FROM OLD.verification_status
           AND NEW.verified_by IS NOT DISTINCT FROM OLD.verified_by
           AND NEW.verification_note IS NOT DISTINCT FROM OLD.verification_note THEN
            RAISE EXCEPTION 'D3_VERIFICATION: verified_at changes only with a logged verification change';
        END IF;
        NEW.verified_at := now();
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: cell_tower_version_insert_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.cell_tower_version_insert_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.verification_status IS DISTINCT FROM 'unverified'
       OR NEW.verified_by IS NOT NULL
       OR NEW.verified_at IS NOT NULL
       OR NEW.verification_note IS NOT NULL THEN
        RAISE EXCEPTION 'D3_VERIFICATION: a new tower version must start unverified';
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: d3_append_only_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.d3_append_only_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: %.% is append-only (% not allowed)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
END;
$$;


--
-- Name: d3_event_outbox_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.d3_event_outbox_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox events cannot be deleted (event_id=%)',
            OLD.event_id;
    END IF;

    IF NEW.outbox_id IS DISTINCT FROM OLD.outbox_id
       OR NEW.event_id IS DISTINCT FROM OLD.event_id
       OR NEW.event_kind IS DISTINCT FROM OLD.event_kind
       OR NEW.aggregate_key IS DISTINCT FROM OLD.aggregate_key
       OR NEW.sequence_no IS DISTINCT FROM OLD.sequence_no
       OR NEW.payload IS DISTINCT FROM OLD.payload
       OR NEW.payload_sha256 IS DISTINCT FROM OLD.payload_sha256
       OR NEW.occurred_at IS DISTINCT FROM OLD.occurred_at
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox event % content cannot change', OLD.event_id;
    END IF;

    IF NEW.attempts < OLD.attempts THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: outbox attempt count cannot decrease (event %)',
            OLD.event_id;
    END IF;

    IF NEW.attempts_at_replay IS DISTINCT FROM OLD.attempts_at_replay
       AND NOT (OLD.status = 'dead_letter' AND NEW.status = 'pending'
                AND NEW.attempts_at_replay = NEW.attempts) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: replay accounting of event % changes only on a manual'
            ' replay', OLD.event_id;
    END IF;

    IF OLD.status = 'delivered' THEN
        IF NEW.status <> 'delivered'
           OR NEW.attempts IS DISTINCT FROM OLD.attempts
           OR NEW.receipt_id IS DISTINCT FROM OLD.receipt_id
           OR NEW.delivered_at IS DISTINCT FROM OLD.delivered_at
           OR NEW.last_error IS DISTINCT FROM OLD.last_error
           OR NEW.last_error_code IS DISTINCT FROM OLD.last_error_code
           OR NEW.last_attempt_at IS DISTINCT FROM OLD.last_attempt_at
           OR NEW.next_attempt_at IS DISTINCT FROM OLD.next_attempt_at
           OR NEW.lease_owner IS DISTINCT FROM OLD.lease_owner
           OR NEW.lease_token IS DISTINCT FROM OLD.lease_token
           OR NEW.lease_expires_at IS DISTINCT FROM OLD.lease_expires_at
           OR (OLD.reconciled_at IS NOT NULL
               AND NEW.reconciled_at IS DISTINCT FROM OLD.reconciled_at) THEN
            RAISE EXCEPTION 'D3_IMMUTABLE: delivered event % can only be marked reconciled once',
                OLD.event_id;
        END IF;
    ELSIF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'pending'
             AND NEW.status IN ('processing', 'retrying', 'delivered', 'dead_letter'))
            OR (OLD.status = 'processing'
             AND NEW.status IN ('retrying', 'delivered', 'dead_letter'))
            OR (OLD.status = 'retrying'
             AND NEW.status IN ('processing', 'delivered', 'dead_letter'))
            OR (OLD.status = 'dead_letter' AND NEW.status IN ('pending', 'delivered'))
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: outbox event % cannot move from % to %',
                OLD.event_id, OLD.status, NEW.status;
        END IF;
    END IF;

    -- A new claim (or the re-claim of an expired lease) must count as an attempt.
    IF NEW.status = 'processing'
       AND NEW.lease_token IS DISTINCT FROM OLD.lease_token
       AND NEW.attempts <> OLD.attempts + 1 THEN
        RAISE EXCEPTION 'D3_INVALID_TRANSITION: claiming event % must add exactly one attempt',
            OLD.event_id;
    END IF;

    RETURN NEW;
END;
$$;


--
-- Name: d3_file_object_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.d3_file_object_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: d3_file_object rows cannot be deleted (file_id=%)',
            OLD.file_id;
    END IF;

    IF OLD.status IN ('final', 'rejected_content', 'rejected_malware', 'failed') THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: file object % is in terminal status %',
            OLD.file_id, OLD.status;
    END IF;

    IF NEW.file_id IS DISTINCT FROM OLD.file_id
       OR NEW.purpose IS DISTINCT FROM OLD.purpose
       OR NEW.case_id IS DISTINCT FROM OLD.case_id
       OR NEW.original_file_name IS DISTINCT FROM OLD.original_file_name
       OR NEW.declared_media_type IS DISTINCT FROM OLD.declared_media_type
       OR NEW.created_by IS DISTINCT FROM OLD.created_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: identity columns of file object % cannot change',
            OLD.file_id;
    END IF;

    IF (OLD.content_sha256 IS NOT NULL AND NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256)
       OR (OLD.ciphertext_sha256 IS NOT NULL
           AND NEW.ciphertext_sha256 IS DISTINCT FROM OLD.ciphertext_sha256)
       OR (OLD.size_bytes IS NOT NULL AND NEW.size_bytes IS DISTINCT FROM OLD.size_bytes)
       OR (OLD.storage_path IS NOT NULL AND NEW.storage_path IS DISTINCT FROM OLD.storage_path)
       OR (OLD.key_version IS NOT NULL AND NEW.key_version IS DISTINCT FROM OLD.key_version)
       OR (OLD.encryption_format IS NOT NULL
           AND NEW.encryption_format IS DISTINCT FROM OLD.encryption_format)
       OR (OLD.detected_media_type IS NOT NULL
           AND NEW.detected_media_type IS DISTINCT FROM OLD.detected_media_type) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: write-once columns of file object % cannot change',
            OLD.file_id;
    END IF;

    IF (OLD.reviewed_by IS NOT NULL AND NEW.reviewed_by IS DISTINCT FROM OLD.reviewed_by)
       OR (OLD.reviewed_at IS NOT NULL AND NEW.reviewed_at IS DISTINCT FROM OLD.reviewed_at)
       OR (OLD.review_note IS NOT NULL AND NEW.review_note IS DISTINCT FROM OLD.review_note) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: the review decision of file object % cannot change',
            OLD.file_id;
    END IF;

    IF NEW.finalized_at IS DISTINCT FROM OLD.finalized_at
       OR NEW.status_changed_at IS DISTINCT FROM OLD.status_changed_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: lifecycle timestamps are set by the database only';
    END IF;

    IF NEW.review_status IS DISTINCT FROM OLD.review_status THEN
        IF NOT (
            (OLD.review_status IS NULL AND NEW.review_status = 'pending')
            OR (OLD.review_status = 'pending'
                AND NEW.review_status IN ('release_approved', 'rejected'))
            OR (OLD.review_status = 'release_approved' AND NEW.review_status = 'released')
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: review of % cannot move from % to %',
                OLD.file_id, OLD.review_status, NEW.review_status;
        END IF;
    END IF;

    IF NEW.status IS DISTINCT FROM OLD.status THEN
        IF NOT (
            (OLD.status = 'staging'
             AND NEW.status IN ('quarantined', 'final', 'rejected_content', 'failed'))
            OR (OLD.status = 'quarantined'
             AND NEW.status IN ('final', 'rejected_content', 'rejected_malware', 'failed'))
        ) THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: file object % cannot move from % to %',
                OLD.file_id, OLD.status, NEW.status;
        END IF;

        IF OLD.status = 'staging' AND NEW.status = 'final' AND NEW.purpose <> 'report' THEN
            RAISE EXCEPTION 'D3_RELEASE_DENIED: uploaded file % must pass quarantine',
                OLD.file_id;
        END IF;

        IF OLD.status = 'quarantined' AND NEW.status = 'final' AND (
            NEW.review_status IS NULL
            OR NEW.review_status NOT IN ('release_approved', 'released')
            OR NEW.reviewed_by IS NULL
            OR NEW.reviewed_by = NEW.created_by
            OR NEW.scan_status IS DISTINCT FROM 'clean'
        ) THEN
            RAISE EXCEPTION 'D3_RELEASE_DENIED: file % requires a clean scan and an approved '
                'manual review by a different user', OLD.file_id;
        END IF;

        IF NEW.status = 'rejected_malware' AND NEW.scan_status IS DISTINCT FROM 'detected' THEN
            RAISE EXCEPTION 'D3_INVALID_TRANSITION: malware rejection of % requires a detected '
                'scan result', OLD.file_id;
        END IF;

        NEW.status_changed_at := now();
        IF NEW.status = 'final' THEN
            NEW.finalized_at := now();
        END IF;
    END IF;

    RETURN NEW;
END;
$$;


--
-- Name: d3_forbid_truncate(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.d3_forbid_truncate() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: TRUNCATE of %.% is not allowed', TG_TABLE_SCHEMA, TG_TABLE_NAME;
END;
$$;


--
-- Name: d3_outbox_delivery_log_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.d3_outbox_delivery_log_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: the outbox delivery log is append-only';
END;
$$;


--
-- Name: location_finding_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.location_finding_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
DECLARE
    review_columns text[] := ARRAY['review_status', 'reviewed_by', 'reviewed_at', 'review_note'];
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: findings cannot be deleted (finding_id=%)', OLD.finding_id;
    END IF;
    IF (to_jsonb(NEW) - review_columns) IS DISTINCT FROM (to_jsonb(OLD) - review_columns) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: finding content is write-once (finding_id=%)',
            OLD.finding_id;
    END IF;
    IF OLD.review_status <> 'pending_review' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: finding % is already reviewed', OLD.finding_id;
    END IF;
    IF NEW.review_status NOT IN ('accepted', 'rejected') THEN
        RAISE EXCEPTION 'D3_INVALID_TRANSITION: a review decides accepted or rejected';
    END IF;
    IF NEW.reviewed_by IS NULL OR NEW.review_note IS NULL
       OR char_length(btrim(NEW.review_note)) < 3 THEN
        RAISE EXCEPTION 'D3_REVIEW: a review needs a reviewer and a note';
    END IF;
    IF NEW.reviewed_by = OLD.created_by THEN
        RAISE EXCEPTION 'D3_REVIEW: the creator cannot review their own finding';
    END IF;
    NEW.reviewed_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: location_finding_insert_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.location_finding_insert_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.review_status IS DISTINCT FROM 'pending_review'
       OR NEW.reviewed_by IS NOT NULL OR NEW.reviewed_at IS NOT NULL
       OR NEW.review_note IS NOT NULL THEN
        RAISE EXCEPTION 'D3_INVALID_INSERT: a finding must start as pending_review';
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: summary_final_insert_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.summary_final_insert_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.version IS DISTINCT FROM (
        SELECT coalesce(max(version), 0) + 1 FROM cdr_d3.summary_final
        WHERE case_id = NEW.case_id
    ) THEN
        RAISE EXCEPTION 'D3_FINALIZE: version % is not the next version of case %',
            NEW.version, NEW.case_id;
    END IF;
    IF EXISTS (
        SELECT 1 FROM cdr_d3.analyst_note
        WHERE case_id = NEW.case_id AND created_by = NEW.finalized_by
    ) THEN
        RAISE EXCEPTION 'D3_FINALIZE: an author of the case notes cannot finalise its summary';
    END IF;
    NEW.finalized_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: tower_append_only_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.tower_append_only_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: %.% is append-only (% not allowed)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
END;
$$;


--
-- Name: tower_import_batch_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.tower_import_batch_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batches cannot be deleted (batch_id=%)',
            OLD.batch_id;
    END IF;
    IF NEW.batch_id IS DISTINCT FROM OLD.batch_id
       OR NEW.file_id IS DISTINCT FROM OLD.file_id
       OR NEW.source_type IS DISTINCT FROM OLD.source_type
       OR NEW.source_reference IS DISTINCT FROM OLD.source_reference
       OR NEW.operator_code IS DISTINCT FROM OLD.operator_code
       OR NEW.identifier_format IS DISTINCT FROM OLD.identifier_format
       OR NEW.effective_from IS DISTINCT FROM OLD.effective_from
       OR NEW.requested_by IS DISTINCT FROM OLD.requested_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batch identity columns are write-once';
    END IF;
    IF OLD.status IN ('validated_only', 'completed', 'partially_completed', 'failed', 'rejected_duplicate', 'rejected_content') THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batch % is final (status %)',
            OLD.batch_id, OLD.status;
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'awaiting_release' AND NEW.status IN
            ('validating', 'rejected_duplicate', 'rejected_content', 'failed'))
        OR (OLD.status = 'validating' AND NEW.status IN
            ('validated_only', 'processing', 'rejected_duplicate', 'rejected_content', 'failed'))
        OR (OLD.status = 'processing' AND NEW.status IN
            ('completed', 'partially_completed', 'failed'))) THEN
        RAISE EXCEPTION 'D3_INVALID_TRANSITION: tower import batch % -> %',
            OLD.status, NEW.status;
    END IF;
    IF NEW.status IN ('validated_only', 'completed', 'partially_completed', 'failed', 'rejected_duplicate', 'rejected_content') THEN
        NEW.completed_at := now();
    ELSIF NEW.completed_at IS NOT NULL THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: completed_at is set by the database';
    END IF;
    RETURN NEW;
END;
$$;


--
-- Name: tower_import_batch_insert_guard(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.tower_import_batch_insert_guard() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'awaiting_release'
       OR NEW.completed_at IS NOT NULL
       OR NEW.duplicate_of_batch_id IS NOT NULL
       OR NEW.count_total <> 0 OR NEW.count_accepted <> 0 OR NEW.count_rejected <> 0
       OR NEW.count_warnings <> 0 OR NEW.count_new_versions <> 0
       OR NEW.count_closed_versions <> 0 OR NEW.count_unchanged <> 0 THEN
        RAISE EXCEPTION 'D3_INVALID_INSERT: a tower import batch must start as awaiting_release';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cdr_d3.d3_file_object f
                   WHERE f.file_id = NEW.file_id AND f.purpose = 'tower_source') THEN
        RAISE EXCEPTION 'D3_INVALID_INSERT: a tower import batch needs a tower_source file';
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END;
$$;


--
-- Name: tower_set_recorded_at(); Type: FUNCTION; Schema: cdr_d3; Owner: -
--

CREATE FUNCTION cdr_d3.tower_set_recorded_at() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    NEW.recorded_at := now();
    RETURN NEW;
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: alembic_version; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.alembic_version (
    version_num character varying(32) NOT NULL
);


--
-- Name: analyst_note; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.analyst_note (
    note_id uuid NOT NULL,
    case_id character varying(64) NOT NULL,
    finding_id uuid,
    text text NOT NULL,
    created_by character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_analyst_note_case_id_format CHECK (((case_id)::text ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'::text)),
    CONSTRAINT ck_analyst_note_text_length CHECK (((char_length(text) >= 1) AND (char_length(text) <= 4000)))
);


--
-- Name: cell_tower_verification_log; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.cell_tower_verification_log (
    log_id bigint NOT NULL,
    tower_version_id uuid NOT NULL,
    old_status character varying(16) NOT NULL,
    new_status character varying(16) NOT NULL,
    note text,
    actor character varying(64) NOT NULL,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_cell_tower_verification_log_status_valid CHECK ((((old_status)::text = ANY ((ARRAY['unverified'::character varying, 'verified'::character varying, 'disputed'::character varying, 'retired'::character varying])::text[])) AND ((new_status)::text = ANY ((ARRAY['unverified'::character varying, 'verified'::character varying, 'disputed'::character varying, 'retired'::character varying])::text[]))))
);


--
-- Name: cell_tower_verification_log_log_id_seq; Type: SEQUENCE; Schema: cdr_d3; Owner: -
--

ALTER TABLE cdr_d3.cell_tower_verification_log ALTER COLUMN log_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME cdr_d3.cell_tower_verification_log_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: cell_tower_version; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.cell_tower_version (
    tower_version_id uuid NOT NULL,
    logical_key character varying(96) NOT NULL,
    network_generation character varying(2) NOT NULL,
    mcc character(3) NOT NULL,
    mnc character varying(3) NOT NULL,
    operator_code character varying(16),
    area_code_type character varying(3) NOT NULL,
    area_code integer,
    cell_id_kind character varying(8) NOT NULL,
    cell_identity bigint NOT NULL,
    site_id bigint,
    local_cell_id bigint,
    raw_identifier jsonb NOT NULL,
    latitude numeric(9,6),
    longitude numeric(9,6),
    location public.geography(Point,4326),
    coordinates_status character varying(16) NOT NULL,
    address text,
    ward character varying(64),
    municipality character varying(128),
    district character varying(64),
    province character varying(64),
    area_label character varying(128),
    site_name character varying(128),
    azimuth_deg smallint,
    beamwidth_deg smallint,
    coverage_basis character varying(32),
    coverage_radius_m integer,
    coverage_source_reference character varying(255),
    coverage_verified_by character varying(64),
    coverage_verified_at timestamp with time zone,
    source_type character varying(24) NOT NULL,
    source_reference character varying(255),
    batch_id uuid,
    source_row_number integer,
    source_file_id uuid,
    verification_status character varying(16) DEFAULT 'unverified'::character varying NOT NULL,
    verified_by character varying(64),
    verified_at timestamp with time zone,
    verification_note text,
    valid_from timestamp with time zone NOT NULL,
    valid_to timestamp with time zone,
    validity tstzrange GENERATED ALWAYS AS (tstzrange(valid_from, valid_to, '[)'::text)) STORED,
    change_type character varying(16) NOT NULL,
    supersedes_version_id uuid,
    created_by character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    cell_attribution character varying(8) DEFAULT 'unknown'::character varying NOT NULL,
    telecom_circle character varying(64),
    pincode character(6),
    CONSTRAINT ck_cell_tower_version_area_code_matches_generation CHECK (((((network_generation)::text = ANY ((ARRAY['2G'::character varying, '3G'::character varying])::text[])) AND ((area_code_type)::text = 'LAC'::text) AND (area_code IS NOT NULL) AND ((area_code >= 0) AND (area_code <= 65535))) OR (((network_generation)::text = '4G'::text) AND ((area_code_type)::text = 'TAC'::text) AND ((area_code IS NULL) OR ((area_code >= 0) AND (area_code <= 65535)))) OR (((network_generation)::text = '5G'::text) AND ((area_code_type)::text = 'TAC'::text) AND ((area_code IS NULL) OR ((area_code >= 0) AND (area_code <= 16777215)))))),
    CONSTRAINT ck_cell_tower_version_attribution CHECK (((cell_attribution)::text = ANY ((ARRAY['a_party'::character varying, 'b_party'::character varying, 'unknown'::character varying])::text[]))),
    CONSTRAINT ck_cell_tower_version_azimuth_range CHECK (((azimuth_deg IS NULL) OR ((azimuth_deg >= 0) AND (azimuth_deg <= 359)))),
    CONSTRAINT ck_cell_tower_version_beamwidth_range CHECK (((beamwidth_deg IS NULL) OR ((beamwidth_deg >= 1) AND (beamwidth_deg <= 360)))),
    CONSTRAINT ck_cell_tower_version_cell_identity_range CHECK (((cell_identity >= 0) AND (cell_identity <
CASE cell_id_kind
    WHEN 'ci16'::text THEN (65536)::bigint
    WHEN 'cid16'::text THEN (65536)::bigint
    WHEN 'ucid28'::text THEN (268435456)::bigint
    WHEN 'eci28'::text THEN (268435456)::bigint
    ELSE '68719476736'::bigint
END))),
    CONSTRAINT ck_cell_tower_version_cell_kind_matches_generation CHECK (((((network_generation)::text = '2G'::text) AND ((cell_id_kind)::text = 'ci16'::text)) OR (((network_generation)::text = '3G'::text) AND ((cell_id_kind)::text = ANY ((ARRAY['cid16'::character varying, 'ucid28'::character varying])::text[]))) OR (((network_generation)::text = '4G'::text) AND ((cell_id_kind)::text = 'eci28'::text)) OR (((network_generation)::text = '5G'::text) AND ((cell_id_kind)::text = 'nci36'::text)))),
    CONSTRAINT ck_cell_tower_version_change_type_valid CHECK (((change_type)::text = ANY ((ARRAY['initial'::character varying, 'update'::character varying, 'retirement'::character varying])::text[]))),
    CONSTRAINT ck_cell_tower_version_coordinates_pair CHECK (((latitude IS NULL) = (longitude IS NULL))),
    CONSTRAINT ck_cell_tower_version_coordinates_status_valid CHECK ((((coordinates_status)::text = ANY ((ARRAY['present'::character varying, 'missing'::character varying, 'disputed'::character varying])::text[])) AND (((coordinates_status)::text <> 'present'::text) OR (latitude IS NOT NULL)) AND (((coordinates_status)::text <> 'missing'::text) OR (latitude IS NULL)))),
    CONSTRAINT ck_cell_tower_version_coverage_radius_positive CHECK (((coverage_radius_m IS NULL) OR (coverage_radius_m > 0))),
    CONSTRAINT ck_cell_tower_version_generation_valid CHECK (((network_generation)::text = ANY ((ARRAY['2G'::character varying, '3G'::character varying, '4G'::character varying, '5G'::character varying])::text[]))),
    CONSTRAINT ck_cell_tower_version_latitude_range CHECK (((latitude IS NULL) OR ((latitude >= ('-90'::integer)::numeric) AND (latitude <= (90)::numeric)))),
    CONSTRAINT ck_cell_tower_version_location_matches_coordinates CHECK ((((location IS NULL) = (latitude IS NULL)) AND ((location IS NULL) OR ((abs((public.st_y((location)::public.geometry) - (latitude)::double precision)) < (0.0000005)::double precision) AND (abs((public.st_x((location)::public.geometry) - (longitude)::double precision)) < (0.0000005)::double precision))))),
    CONSTRAINT ck_cell_tower_version_logical_key_consistent CHECK (((logical_key)::text = (((((((network_generation)::text || ':'::text) || (mcc)::text) || '-'::text) || (mnc)::text) || ':'::text) ||
CASE cell_id_kind
    WHEN 'ci16'::text THEN (((('LAC='::text || (area_code)::text) || ':'::text) || 'CI='::text) || (cell_identity)::text)
    WHEN 'cid16'::text THEN (((('LAC='::text || (area_code)::text) || ':'::text) || 'CID16='::text) || (cell_identity)::text)
    WHEN 'ucid28'::text THEN (((('LAC='::text || (area_code)::text) || ':'::text) || 'UCID='::text) || (cell_identity)::text)
    WHEN 'eci28'::text THEN ('ECI='::text || (cell_identity)::text)
    ELSE ('NCI='::text || (cell_identity)::text)
END))),
    CONSTRAINT ck_cell_tower_version_longitude_range CHECK (((longitude IS NULL) OR ((longitude >= ('-180'::integer)::numeric) AND (longitude <= (180)::numeric)))),
    CONSTRAINT ck_cell_tower_version_mcc_digits CHECK ((mcc ~ '^[0-9]{3}$'::text)),
    CONSTRAINT ck_cell_tower_version_mnc_digits CHECK (((mnc)::text ~ '^[0-9]{2,3}$'::text)),
    CONSTRAINT ck_cell_tower_version_pincode CHECK (((pincode IS NULL) OR (pincode ~ '^[1-9][0-9]{5}$'::text))),
    CONSTRAINT ck_cell_tower_version_source_row_positive CHECK (((source_row_number IS NULL) OR (source_row_number >= 1))),
    CONSTRAINT ck_cell_tower_version_source_type_valid CHECK (((source_type)::text = ANY ((ARRAY['operator_list'::character varying, 'regulator'::character varying, 'field_survey'::character varying, 'manual'::character varying])::text[]))),
    CONSTRAINT ck_cell_tower_version_supersedes_consistent CHECK ((((change_type)::text = 'initial'::text) = (supersedes_version_id IS NULL))),
    CONSTRAINT ck_cell_tower_version_valid_to_after_valid_from CHECK (((valid_to IS NULL) OR (valid_to > valid_from))),
    CONSTRAINT ck_cell_tower_version_verification_has_actor CHECK ((((verification_status)::text = 'unverified'::text) OR (verified_by IS NOT NULL))),
    CONSTRAINT ck_cell_tower_version_verification_status_valid CHECK (((verification_status)::text = ANY ((ARRAY['unverified'::character varying, 'verified'::character varying, 'disputed'::character varying, 'retired'::character varying])::text[])))
);


--
-- Name: d3_event_outbox; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.d3_event_outbox (
    outbox_id bigint NOT NULL,
    event_id uuid NOT NULL,
    event_kind character varying(8) NOT NULL,
    aggregate_key character varying(128) NOT NULL,
    sequence_no bigint NOT NULL,
    payload jsonb NOT NULL,
    payload_sha256 character(64) NOT NULL,
    status character varying(16) DEFAULT 'pending'::character varying NOT NULL,
    attempts integer DEFAULT 0 NOT NULL,
    next_attempt_at timestamp with time zone DEFAULT now() NOT NULL,
    last_error text,
    receipt_id character varying(128),
    occurred_at timestamp with time zone NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    delivered_at timestamp with time zone,
    reconciled_at timestamp with time zone,
    lease_owner character varying(128),
    lease_token uuid,
    lease_expires_at timestamp with time zone,
    last_attempt_at timestamp with time zone,
    last_error_code character varying(32),
    attempts_at_replay integer DEFAULT 0 NOT NULL,
    CONSTRAINT ck_d3_event_outbox_attempts_non_negative CHECK ((attempts >= 0)),
    CONSTRAINT ck_d3_event_outbox_delivered_has_receipt CHECK ((((status)::text <> 'delivered'::text) OR ((delivered_at IS NOT NULL) AND (receipt_id IS NOT NULL)))),
    CONSTRAINT ck_d3_event_outbox_event_kind_valid CHECK (((event_kind)::text = ANY ((ARRAY['audit'::character varying, 'custody'::character varying])::text[]))),
    CONSTRAINT ck_d3_event_outbox_lease_consistent CHECK (((((status)::text = 'processing'::text) AND (lease_owner IS NOT NULL) AND (lease_token IS NOT NULL) AND (lease_expires_at IS NOT NULL)) OR (((status)::text <> 'processing'::text) AND (lease_owner IS NULL) AND (lease_token IS NULL) AND (lease_expires_at IS NULL)))),
    CONSTRAINT ck_d3_event_outbox_payload_sha256_hex CHECK ((payload_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_d3_event_outbox_reconciled_only_delivered CHECK (((reconciled_at IS NULL) OR ((status)::text = 'delivered'::text))),
    CONSTRAINT ck_d3_event_outbox_replay_within_attempts CHECK (((attempts_at_replay >= 0) AND (attempts_at_replay <= attempts))),
    CONSTRAINT ck_d3_event_outbox_sequence_positive CHECK ((sequence_no >= 1)),
    CONSTRAINT ck_d3_event_outbox_status_valid CHECK (((status)::text = ANY ((ARRAY['pending'::character varying, 'retrying'::character varying, 'delivered'::character varying, 'dead_letter'::character varying, 'processing'::character varying])::text[])))
);


--
-- Name: d3_event_outbox_outbox_id_seq; Type: SEQUENCE; Schema: cdr_d3; Owner: -
--

ALTER TABLE cdr_d3.d3_event_outbox ALTER COLUMN outbox_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME cdr_d3.d3_event_outbox_outbox_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: d3_file_object; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.d3_file_object (
    file_id uuid NOT NULL,
    purpose character varying(32) NOT NULL,
    status character varying(24) DEFAULT 'staging'::character varying NOT NULL,
    case_id character varying(64),
    original_file_name character varying(255),
    declared_media_type character varying(100),
    detected_media_type character varying(100),
    size_bytes bigint,
    content_sha256 character(64),
    ciphertext_sha256 character(64),
    storage_path text,
    key_version character varying(64),
    encryption_format character varying(16),
    scan_status character varying(24),
    scan_details jsonb,
    rejection_reason text,
    created_by character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    status_changed_at timestamp with time zone DEFAULT now() NOT NULL,
    finalized_at timestamp with time zone,
    quarantine_reason character varying(64),
    validation_report jsonb,
    review_status character varying(24),
    reviewed_by character varying(64),
    reviewed_at timestamp with time zone,
    review_note text,
    CONSTRAINT ck_d3_file_object_ciphertext_sha256_hex CHECK (((ciphertext_sha256 IS NULL) OR (ciphertext_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_d3_file_object_content_sha256_hex CHECK (((content_sha256 IS NULL) OR (content_sha256 ~ '^[0-9a-f]{64}$'::text))),
    CONSTRAINT ck_d3_file_object_final_is_complete CHECK ((((status)::text <> 'final'::text) OR ((content_sha256 IS NOT NULL) AND (ciphertext_sha256 IS NOT NULL) AND (size_bytes IS NOT NULL) AND (storage_path IS NOT NULL) AND (key_version IS NOT NULL) AND (encryption_format IS NOT NULL) AND (finalized_at IS NOT NULL)))),
    CONSTRAINT ck_d3_file_object_purpose_valid CHECK (((purpose)::text = ANY ((ARRAY['tower_source'::character varying, 'report'::character varying])::text[]))),
    CONSTRAINT ck_d3_file_object_review_status_valid CHECK (((review_status IS NULL) OR ((review_status)::text = ANY ((ARRAY['pending'::character varying, 'release_approved'::character varying, 'released'::character varying, 'rejected'::character varying])::text[])))),
    CONSTRAINT ck_d3_file_object_scan_status_valid CHECK (((scan_status IS NULL) OR ((scan_status)::text = ANY ((ARRAY['not_required'::character varying, 'pending'::character varying, 'clean'::character varying, 'detected'::character varying, 'error'::character varying, 'unavailable'::character varying, 'timeout'::character varying, 'inconclusive'::character varying])::text[])))),
    CONSTRAINT ck_d3_file_object_size_non_negative CHECK (((size_bytes IS NULL) OR (size_bytes >= 0))),
    CONSTRAINT ck_d3_file_object_status_valid CHECK (((status)::text = ANY ((ARRAY['staging'::character varying, 'quarantined'::character varying, 'final'::character varying, 'rejected_content'::character varying, 'rejected_malware'::character varying, 'failed'::character varying])::text[])))
);


--
-- Name: d3_outbox_delivery_log; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.d3_outbox_delivery_log (
    log_id bigint NOT NULL,
    outbox_id bigint NOT NULL,
    event_id uuid NOT NULL,
    action character varying(24) NOT NULL,
    outcome character varying(24) NOT NULL,
    attempt_no integer,
    error_code character varying(32),
    worker_id character varying(128),
    actor character varying(64),
    note character varying(500),
    receipt_id character varying(128),
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_d3_outbox_delivery_log_action_valid CHECK (((action)::text = ANY ((ARRAY['delivery'::character varying, 'lease_expired'::character varying, 'manual_replay'::character varying, 'reconcile_confirm'::character varying, 'redelivery'::character varying, 'integrity_check'::character varying])::text[]))),
    CONSTRAINT ck_d3_outbox_delivery_log_replay_has_actor_and_note CHECK ((((action)::text <> 'manual_replay'::text) OR ((actor IS NOT NULL) AND (note IS NOT NULL))))
);


--
-- Name: d3_outbox_delivery_log_log_id_seq; Type: SEQUENCE; Schema: cdr_d3; Owner: -
--

ALTER TABLE cdr_d3.d3_outbox_delivery_log ALTER COLUMN log_id ADD GENERATED BY DEFAULT AS IDENTITY (
    SEQUENCE NAME cdr_d3.d3_outbox_delivery_log_log_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: location_finding; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.location_finding (
    finding_id uuid NOT NULL,
    case_id character varying(64) NOT NULL,
    analysis_type character varying(32) NOT NULL,
    title character varying(200) NOT NULL,
    parameters jsonb NOT NULL,
    result jsonb NOT NULL,
    rule_version character varying(32) NOT NULL,
    created_by character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    review_status character varying(16) DEFAULT 'pending_review'::character varying NOT NULL,
    reviewed_by character varying(64),
    reviewed_at timestamp with time zone,
    review_note text,
    CONSTRAINT ck_location_finding_analysis_type_valid CHECK (((analysis_type)::text = ANY ((ARRAY['common_towers'::character varying, 'co_location'::character varying, 'anomalies'::character varying])::text[]))),
    CONSTRAINT ck_location_finding_case_id_format CHECK (((case_id)::text ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'::text)),
    CONSTRAINT ck_location_finding_json_objects CHECK (((jsonb_typeof(parameters) = 'object'::text) AND (jsonb_typeof(result) = 'object'::text))),
    CONSTRAINT ck_location_finding_review_complete CHECK ((((review_status)::text = 'pending_review'::text) = ((reviewed_by IS NULL) AND (reviewed_at IS NULL) AND (review_note IS NULL)))),
    CONSTRAINT ck_location_finding_review_status_valid CHECK (((review_status)::text = ANY ((ARRAY['pending_review'::character varying, 'accepted'::character varying, 'rejected'::character varying])::text[]))),
    CONSTRAINT ck_location_finding_reviewer_not_creator CHECK (((reviewed_by IS NULL) OR ((reviewed_by)::text <> (created_by)::text)))
);


--
-- Name: summary_final; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.summary_final (
    final_id uuid NOT NULL,
    case_id character varying(64) NOT NULL,
    version integer NOT NULL,
    period_from timestamp with time zone NOT NULL,
    period_to timestamp with time zone NOT NULL,
    parameters jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    snapshot_sha256 character(64) NOT NULL,
    rule_version character varying(32) NOT NULL,
    finalized_by character varying(64) NOT NULL,
    finalized_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_summary_final_case_id_format CHECK (((case_id)::text ~ '^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$'::text)),
    CONSTRAINT ck_summary_final_json_objects CHECK (((jsonb_typeof(parameters) = 'object'::text) AND (jsonb_typeof(snapshot) = 'object'::text))),
    CONSTRAINT ck_summary_final_period_order CHECK ((period_from < period_to)),
    CONSTRAINT ck_summary_final_sha256_hex CHECK ((snapshot_sha256 ~ '^[0-9a-f]{64}$'::text)),
    CONSTRAINT ck_summary_final_version_positive CHECK ((version > 0))
);


--
-- Name: tower_import_batch; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.tower_import_batch (
    batch_id uuid NOT NULL,
    file_id uuid NOT NULL,
    source_type character varying(24) NOT NULL,
    source_reference character varying(255),
    operator_code character varying(16),
    identifier_format jsonb NOT NULL,
    effective_from timestamp with time zone NOT NULL,
    status character varying(24) DEFAULT 'awaiting_release'::character varying NOT NULL,
    duplicate_of_batch_id uuid,
    count_total integer DEFAULT 0 NOT NULL,
    count_accepted integer DEFAULT 0 NOT NULL,
    count_rejected integer DEFAULT 0 NOT NULL,
    count_warnings integer DEFAULT 0 NOT NULL,
    count_new_versions integer DEFAULT 0 NOT NULL,
    count_closed_versions integer DEFAULT 0 NOT NULL,
    count_unchanged integer DEFAULT 0 NOT NULL,
    failure_reason character varying(64),
    requested_by character varying(64) NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    completed_at timestamp with time zone,
    CONSTRAINT ck_tower_import_batch_completed_when_terminal CHECK ((((status)::text = ANY ((ARRAY['validated_only'::character varying, 'completed'::character varying, 'partially_completed'::character varying, 'failed'::character varying, 'rejected_duplicate'::character varying, 'rejected_content'::character varying])::text[])) = (completed_at IS NOT NULL))),
    CONSTRAINT ck_tower_import_batch_counts_non_negative CHECK (((count_total >= 0) AND (count_accepted >= 0) AND (count_rejected >= 0) AND (count_warnings >= 0) AND (count_new_versions >= 0) AND (count_closed_versions >= 0) AND (count_unchanged >= 0))),
    CONSTRAINT ck_tower_import_batch_duplicate_not_self CHECK ((duplicate_of_batch_id IS DISTINCT FROM batch_id)),
    CONSTRAINT ck_tower_import_batch_duplicate_reference CHECK ((((status)::text <> 'rejected_duplicate'::text) OR (duplicate_of_batch_id IS NOT NULL))),
    CONSTRAINT ck_tower_import_batch_identifier_format_object CHECK ((jsonb_typeof(identifier_format) = 'object'::text)),
    CONSTRAINT ck_tower_import_batch_source_type_valid CHECK (((source_type)::text = ANY ((ARRAY['operator_list'::character varying, 'regulator'::character varying, 'field_survey'::character varying, 'manual'::character varying])::text[]))),
    CONSTRAINT ck_tower_import_batch_status_valid CHECK (((status)::text = ANY ((ARRAY['awaiting_release'::character varying, 'validating'::character varying, 'processing'::character varying, 'validated_only'::character varying, 'completed'::character varying, 'partially_completed'::character varying, 'failed'::character varying, 'rejected_duplicate'::character varying, 'rejected_content'::character varying])::text[])))
);


--
-- Name: tower_import_error; Type: TABLE; Schema: cdr_d3; Owner: -
--

CREATE TABLE cdr_d3.tower_import_error (
    error_id bigint NOT NULL,
    batch_id uuid NOT NULL,
    row_number integer NOT NULL,
    field_name character varying(64) NOT NULL,
    error_code character varying(48) NOT NULL,
    severity character varying(8) NOT NULL,
    message character varying(500) NOT NULL,
    raw_row jsonb,
    recorded_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT ck_tower_import_error_row_number_positive CHECK ((row_number >= 1)),
    CONSTRAINT ck_tower_import_error_severity_valid CHECK (((severity)::text = ANY ((ARRAY['error'::character varying, 'warning'::character varying])::text[])))
);


--
-- Name: tower_import_error_error_id_seq; Type: SEQUENCE; Schema: cdr_d3; Owner: -
--

ALTER TABLE cdr_d3.tower_import_error ALTER COLUMN error_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME cdr_d3.tower_import_error_error_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: alembic_version alembic_version_pkc; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.alembic_version
    ADD CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num);


--
-- Name: analyst_note pk_analyst_note; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.analyst_note
    ADD CONSTRAINT pk_analyst_note PRIMARY KEY (note_id);


--
-- Name: cell_tower_verification_log pk_cell_tower_verification_log; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_verification_log
    ADD CONSTRAINT pk_cell_tower_verification_log PRIMARY KEY (log_id);


--
-- Name: cell_tower_version pk_cell_tower_version; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT pk_cell_tower_version PRIMARY KEY (tower_version_id);


--
-- Name: d3_event_outbox pk_d3_event_outbox; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_event_outbox
    ADD CONSTRAINT pk_d3_event_outbox PRIMARY KEY (outbox_id);


--
-- Name: d3_file_object pk_d3_file_object; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_file_object
    ADD CONSTRAINT pk_d3_file_object PRIMARY KEY (file_id);


--
-- Name: d3_outbox_delivery_log pk_d3_outbox_delivery_log; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_outbox_delivery_log
    ADD CONSTRAINT pk_d3_outbox_delivery_log PRIMARY KEY (log_id);


--
-- Name: location_finding pk_location_finding; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.location_finding
    ADD CONSTRAINT pk_location_finding PRIMARY KEY (finding_id);


--
-- Name: summary_final pk_summary_final; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.summary_final
    ADD CONSTRAINT pk_summary_final PRIMARY KEY (final_id);


--
-- Name: tower_import_batch pk_tower_import_batch; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_batch
    ADD CONSTRAINT pk_tower_import_batch PRIMARY KEY (batch_id);


--
-- Name: tower_import_error pk_tower_import_error; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_error
    ADD CONSTRAINT pk_tower_import_error PRIMARY KEY (error_id);


--
-- Name: cell_tower_version uq_cell_tower_version_logical_key_valid_from; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT uq_cell_tower_version_logical_key_valid_from UNIQUE (logical_key, valid_from);


--
-- Name: cell_tower_version uq_cell_tower_version_tower_version_id_logical_key; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT uq_cell_tower_version_tower_version_id_logical_key UNIQUE (tower_version_id, logical_key);


--
-- Name: d3_event_outbox uq_d3_event_outbox_aggregate_key_sequence_no; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_event_outbox
    ADD CONSTRAINT uq_d3_event_outbox_aggregate_key_sequence_no UNIQUE (aggregate_key, sequence_no);


--
-- Name: d3_event_outbox uq_d3_event_outbox_event_id; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_event_outbox
    ADD CONSTRAINT uq_d3_event_outbox_event_id UNIQUE (event_id);


--
-- Name: location_finding uq_location_finding_finding_id_case_id; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.location_finding
    ADD CONSTRAINT uq_location_finding_finding_id_case_id UNIQUE (finding_id, case_id);


--
-- Name: summary_final uq_summary_final_case_id_version; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.summary_final
    ADD CONSTRAINT uq_summary_final_case_id_version UNIQUE (case_id, version);


--
-- Name: tower_import_batch uq_tower_import_batch_batch_id_file_id; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_batch
    ADD CONSTRAINT uq_tower_import_batch_batch_id_file_id UNIQUE (batch_id, file_id);


--
-- Name: cell_tower_version xc_cell_tower_version_no_overlap; Type: CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT xc_cell_tower_version_no_overlap EXCLUDE USING gist (logical_key WITH =, validity WITH &&);


--
-- Name: ix_analyst_note_case_id_created_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_analyst_note_case_id_created_at ON cdr_d3.analyst_note USING btree (case_id, created_at);


--
-- Name: ix_cell_tower_verification_log_tower_version_id; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_verification_log_tower_version_id ON cdr_d3.cell_tower_verification_log USING btree (tower_version_id);


--
-- Name: ix_cell_tower_version_batch_id; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_batch_id ON cdr_d3.cell_tower_version USING btree (batch_id);


--
-- Name: ix_cell_tower_version_district; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_district ON cdr_d3.cell_tower_version USING btree (district);


--
-- Name: ix_cell_tower_version_location; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_location ON cdr_d3.cell_tower_version USING gist (location);


--
-- Name: ix_cell_tower_version_mcc_mnc_network_generation_cell_identity; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_mcc_mnc_network_generation_cell_identity ON cdr_d3.cell_tower_version USING btree (mcc, mnc, network_generation, cell_identity);


--
-- Name: ix_cell_tower_version_operator_code_site_id; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_operator_code_site_id ON cdr_d3.cell_tower_version USING btree (operator_code, site_id);


--
-- Name: ix_cell_tower_version_verification_status; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_cell_tower_version_verification_status ON cdr_d3.cell_tower_version USING btree (verification_status);


--
-- Name: ix_d3_event_outbox_due; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_event_outbox_due ON cdr_d3.d3_event_outbox USING btree (next_attempt_at) WHERE ((status)::text = ANY ((ARRAY['pending'::character varying, 'retrying'::character varying])::text[]));


--
-- Name: ix_d3_event_outbox_lease_expires_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_event_outbox_lease_expires_at ON cdr_d3.d3_event_outbox USING btree (lease_expires_at) WHERE ((status)::text = 'processing'::text);


--
-- Name: ix_d3_event_outbox_order; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_event_outbox_order ON cdr_d3.d3_event_outbox USING btree (aggregate_key, event_kind, sequence_no);


--
-- Name: ix_d3_event_outbox_status_created_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_event_outbox_status_created_at ON cdr_d3.d3_event_outbox USING btree (status, created_at);


--
-- Name: ix_d3_file_object_content_sha256; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_file_object_content_sha256 ON cdr_d3.d3_file_object USING btree (content_sha256);


--
-- Name: ix_d3_file_object_purpose_status; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_file_object_purpose_status ON cdr_d3.d3_file_object USING btree (purpose, status);


--
-- Name: ix_d3_file_object_status_created_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_file_object_status_created_at ON cdr_d3.d3_file_object USING btree (status, created_at);


--
-- Name: ix_d3_outbox_delivery_log_event_id; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_d3_outbox_delivery_log_event_id ON cdr_d3.d3_outbox_delivery_log USING btree (event_id, log_id);


--
-- Name: ix_location_finding_case_id_created_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_location_finding_case_id_created_at ON cdr_d3.location_finding USING btree (case_id, created_at);


--
-- Name: ix_summary_final_case_id_finalized_at; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_summary_final_case_id_finalized_at ON cdr_d3.summary_final USING btree (case_id, finalized_at);


--
-- Name: ix_tower_import_batch_file_id; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_tower_import_batch_file_id ON cdr_d3.tower_import_batch USING btree (file_id);


--
-- Name: ix_tower_import_error_batch_id_row_number; Type: INDEX; Schema: cdr_d3; Owner: -
--

CREATE INDEX ix_tower_import_error_batch_id_row_number ON cdr_d3.tower_import_error USING btree (batch_id, row_number);


--
-- Name: analyst_note trg_analyst_note_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_analyst_note_guard BEFORE DELETE OR UPDATE ON cdr_d3.analyst_note FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_append_only_guard();


--
-- Name: analyst_note trg_analyst_note_insert_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_analyst_note_insert_guard BEFORE INSERT ON cdr_d3.analyst_note FOR EACH ROW EXECUTE FUNCTION cdr_d3.analyst_note_insert_guard();


--
-- Name: analyst_note trg_analyst_note_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_analyst_note_no_truncate BEFORE TRUNCATE ON cdr_d3.analyst_note FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: cell_tower_verification_log trg_cell_tower_verification_log_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_verification_log_guard BEFORE DELETE OR UPDATE ON cdr_d3.cell_tower_verification_log FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_append_only_guard();


--
-- Name: cell_tower_verification_log trg_cell_tower_verification_log_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_verification_log_no_truncate BEFORE TRUNCATE ON cdr_d3.cell_tower_verification_log FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: cell_tower_verification_log trg_cell_tower_verification_log_recorded_at; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_verification_log_recorded_at BEFORE INSERT ON cdr_d3.cell_tower_verification_log FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_set_recorded_at();


--
-- Name: cell_tower_version trg_cell_tower_version_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_version_guard BEFORE DELETE OR UPDATE ON cdr_d3.cell_tower_version FOR EACH ROW EXECUTE FUNCTION cdr_d3.cell_tower_version_guard();


--
-- Name: cell_tower_version trg_cell_tower_version_insert_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_version_insert_guard BEFORE INSERT ON cdr_d3.cell_tower_version FOR EACH ROW EXECUTE FUNCTION cdr_d3.cell_tower_version_insert_guard();


--
-- Name: cell_tower_version trg_cell_tower_version_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_version_no_truncate BEFORE TRUNCATE ON cdr_d3.cell_tower_version FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: cell_tower_version trg_cell_tower_version_verification_log; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_cell_tower_version_verification_log AFTER UPDATE ON cdr_d3.cell_tower_version FOR EACH ROW EXECUTE FUNCTION cdr_d3.cell_tower_verification_log_writer();


--
-- Name: d3_event_outbox trg_d3_event_outbox_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_event_outbox_guard BEFORE DELETE OR UPDATE ON cdr_d3.d3_event_outbox FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_event_outbox_guard();


--
-- Name: d3_event_outbox trg_d3_event_outbox_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_event_outbox_no_truncate BEFORE TRUNCATE ON cdr_d3.d3_event_outbox FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: d3_file_object trg_d3_file_object_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_file_object_guard BEFORE DELETE OR UPDATE ON cdr_d3.d3_file_object FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_file_object_guard();


--
-- Name: d3_file_object trg_d3_file_object_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_file_object_no_truncate BEFORE TRUNCATE ON cdr_d3.d3_file_object FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: d3_outbox_delivery_log trg_d3_outbox_delivery_log_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_outbox_delivery_log_guard BEFORE DELETE OR UPDATE ON cdr_d3.d3_outbox_delivery_log FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_outbox_delivery_log_guard();


--
-- Name: d3_outbox_delivery_log trg_d3_outbox_delivery_log_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_d3_outbox_delivery_log_no_truncate BEFORE TRUNCATE ON cdr_d3.d3_outbox_delivery_log FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: location_finding trg_location_finding_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_location_finding_guard BEFORE DELETE OR UPDATE ON cdr_d3.location_finding FOR EACH ROW EXECUTE FUNCTION cdr_d3.location_finding_guard();


--
-- Name: location_finding trg_location_finding_insert_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_location_finding_insert_guard BEFORE INSERT ON cdr_d3.location_finding FOR EACH ROW EXECUTE FUNCTION cdr_d3.location_finding_insert_guard();


--
-- Name: location_finding trg_location_finding_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_location_finding_no_truncate BEFORE TRUNCATE ON cdr_d3.location_finding FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: summary_final trg_summary_final_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_summary_final_guard BEFORE DELETE OR UPDATE ON cdr_d3.summary_final FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_append_only_guard();


--
-- Name: summary_final trg_summary_final_insert_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_summary_final_insert_guard BEFORE INSERT ON cdr_d3.summary_final FOR EACH ROW EXECUTE FUNCTION cdr_d3.summary_final_insert_guard();


--
-- Name: summary_final trg_summary_final_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_summary_final_no_truncate BEFORE TRUNCATE ON cdr_d3.summary_final FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: tower_import_batch trg_tower_import_batch_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_batch_guard BEFORE DELETE OR UPDATE ON cdr_d3.tower_import_batch FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_import_batch_guard();


--
-- Name: tower_import_batch trg_tower_import_batch_insert_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_batch_insert_guard BEFORE INSERT ON cdr_d3.tower_import_batch FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_import_batch_insert_guard();


--
-- Name: tower_import_batch trg_tower_import_batch_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_batch_no_truncate BEFORE TRUNCATE ON cdr_d3.tower_import_batch FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: tower_import_error trg_tower_import_error_guard; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_error_guard BEFORE DELETE OR UPDATE ON cdr_d3.tower_import_error FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_append_only_guard();


--
-- Name: tower_import_error trg_tower_import_error_no_truncate; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_error_no_truncate BEFORE TRUNCATE ON cdr_d3.tower_import_error FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();


--
-- Name: tower_import_error trg_tower_import_error_recorded_at; Type: TRIGGER; Schema: cdr_d3; Owner: -
--

CREATE TRIGGER trg_tower_import_error_recorded_at BEFORE INSERT ON cdr_d3.tower_import_error FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_set_recorded_at();


--
-- Name: analyst_note fk_analyst_note_finding_id_location_finding; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.analyst_note
    ADD CONSTRAINT fk_analyst_note_finding_id_location_finding FOREIGN KEY (finding_id, case_id) REFERENCES cdr_d3.location_finding(finding_id, case_id);


--
-- Name: cell_tower_verification_log fk_cell_tower_verification_log_tower_version_id_cell_tower_vers; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_verification_log
    ADD CONSTRAINT fk_cell_tower_verification_log_tower_version_id_cell_tower_vers FOREIGN KEY (tower_version_id) REFERENCES cdr_d3.cell_tower_version(tower_version_id);


--
-- Name: cell_tower_version fk_cell_tower_version_batch_id_tower_import_batch; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT fk_cell_tower_version_batch_id_tower_import_batch FOREIGN KEY (batch_id, source_file_id) REFERENCES cdr_d3.tower_import_batch(batch_id, file_id) MATCH FULL;


--
-- Name: cell_tower_version fk_cell_tower_version_source_file_id_d3_file_object; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT fk_cell_tower_version_source_file_id_d3_file_object FOREIGN KEY (source_file_id) REFERENCES cdr_d3.d3_file_object(file_id);


--
-- Name: cell_tower_version fk_cell_tower_version_supersedes_version_id_cell_tower_version; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.cell_tower_version
    ADD CONSTRAINT fk_cell_tower_version_supersedes_version_id_cell_tower_version FOREIGN KEY (supersedes_version_id, logical_key) REFERENCES cdr_d3.cell_tower_version(tower_version_id, logical_key);


--
-- Name: d3_outbox_delivery_log fk_d3_outbox_delivery_log_outbox_id_d3_event_outbox; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.d3_outbox_delivery_log
    ADD CONSTRAINT fk_d3_outbox_delivery_log_outbox_id_d3_event_outbox FOREIGN KEY (outbox_id) REFERENCES cdr_d3.d3_event_outbox(outbox_id);


--
-- Name: tower_import_batch fk_tower_import_batch_duplicate_of_batch_id_tower_import_batch; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_batch
    ADD CONSTRAINT fk_tower_import_batch_duplicate_of_batch_id_tower_import_batch FOREIGN KEY (duplicate_of_batch_id) REFERENCES cdr_d3.tower_import_batch(batch_id);


--
-- Name: tower_import_batch fk_tower_import_batch_file_id_d3_file_object; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_batch
    ADD CONSTRAINT fk_tower_import_batch_file_id_d3_file_object FOREIGN KEY (file_id) REFERENCES cdr_d3.d3_file_object(file_id);


--
-- Name: tower_import_error fk_tower_import_error_batch_id_tower_import_batch; Type: FK CONSTRAINT; Schema: cdr_d3; Owner: -
--

ALTER TABLE ONLY cdr_d3.tower_import_error
    ADD CONSTRAINT fk_tower_import_error_batch_id_tower_import_batch FOREIGN KEY (batch_id) REFERENCES cdr_d3.tower_import_batch(batch_id);


--
-- PostgreSQL database dump complete
--


