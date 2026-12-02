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
-- Name: audit_events_reject_change(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.audit_events_reject_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$;


--
-- Name: number_label_events_reject_change(); Type: FUNCTION; Schema: public; Owner: -
--

CREATE FUNCTION public.number_label_events_reject_change() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'number_label_events is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: audit_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.audit_events (
    event_id bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    analyst_id character varying(150) NOT NULL,
    auth_mode character varying(30) NOT NULL,
    case_id character varying(100),
    action_type character varying(80) NOT NULL,
    resource character varying(255) NOT NULL,
    parameters jsonb DEFAULT '{}'::jsonb NOT NULL,
    result_count integer,
    outcome character varying(30) DEFAULT 'success'::character varying NOT NULL,
    client_ip character varying(64)
);


--
-- Name: audit_events_event_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.audit_events_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: audit_events_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.audit_events_event_id_seq OWNED BY public.audit_events.event_id;


--
-- Name: number_label_events; Type: TABLE; Schema: public; Owner: -
--

CREATE TABLE public.number_label_events (
    label_event_id bigint NOT NULL,
    occurred_at timestamp with time zone DEFAULT now() NOT NULL,
    case_id character varying(100) NOT NULL,
    number character varying(40) NOT NULL,
    label character varying(30),
    note character varying(500),
    set_by character varying(150) NOT NULL,
    auth_mode character varying(30) NOT NULL,
    CONSTRAINT number_label_events_label CHECK (((label IS NULL) OR ((label)::text = ANY ((ARRAY['suspect'::character varying, 'associate'::character varying, 'person_of_interest'::character varying])::text[]))))
);


--
-- Name: number_label_events_label_event_id_seq; Type: SEQUENCE; Schema: public; Owner: -
--

CREATE SEQUENCE public.number_label_events_label_event_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1;


--
-- Name: number_label_events_label_event_id_seq; Type: SEQUENCE OWNED BY; Schema: public; Owner: -
--

ALTER SEQUENCE public.number_label_events_label_event_id_seq OWNED BY public.number_label_events.label_event_id;


--
-- Name: audit_events event_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events ALTER COLUMN event_id SET DEFAULT nextval('public.audit_events_event_id_seq'::regclass);


--
-- Name: number_label_events label_event_id; Type: DEFAULT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.number_label_events ALTER COLUMN label_event_id SET DEFAULT nextval('public.number_label_events_label_event_id_seq'::regclass);


--
-- Name: audit_events audit_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.audit_events
    ADD CONSTRAINT audit_events_pkey PRIMARY KEY (event_id);


--
-- Name: number_label_events number_label_events_pkey; Type: CONSTRAINT; Schema: public; Owner: -
--

ALTER TABLE ONLY public.number_label_events
    ADD CONSTRAINT number_label_events_pkey PRIMARY KEY (label_event_id);


--
-- Name: idx_audit_analyst; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_analyst ON public.audit_events USING btree (analyst_id, occurred_at DESC);


--
-- Name: idx_audit_case_time; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_audit_case_time ON public.audit_events USING btree (case_id, occurred_at DESC);


--
-- Name: idx_number_label_case_number; Type: INDEX; Schema: public; Owner: -
--

CREATE INDEX idx_number_label_case_number ON public.number_label_events USING btree (case_id, number, label_event_id DESC);


--
-- Name: audit_events trg_audit_events_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_audit_events_append_only BEFORE DELETE OR UPDATE ON public.audit_events FOR EACH ROW EXECUTE FUNCTION public.audit_events_reject_change();


--
-- Name: audit_events trg_audit_events_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_audit_events_no_truncate BEFORE TRUNCATE ON public.audit_events FOR EACH STATEMENT EXECUTE FUNCTION public.audit_events_reject_change();


--
-- Name: number_label_events trg_number_label_events_append_only; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_number_label_events_append_only BEFORE DELETE OR UPDATE ON public.number_label_events FOR EACH ROW EXECUTE FUNCTION public.number_label_events_reject_change();


--
-- Name: number_label_events trg_number_label_events_no_truncate; Type: TRIGGER; Schema: public; Owner: -
--

CREATE TRIGGER trg_number_label_events_no_truncate BEFORE TRUNCATE ON public.number_label_events FOR EACH STATEMENT EXECUTE FUNCTION public.number_label_events_reject_change();


--
-- PostgreSQL database dump complete
--


