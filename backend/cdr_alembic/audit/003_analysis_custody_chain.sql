-- Chain of custody for searches, analyses, exports and analyst labels (CDR search part), CDR_SOURCE=c01_view mode.
-- Apply ONLY to the dedicated audit database, as its owner/DBA (after 001_audit_events.sql) - never to Developer 1's database.
-- Replace :writer with the login Developer 2 uses (psql -v writer=cdr_d2_audit).
--
-- One hash chain per case: every event carries the hash of the event before it, so changing, removing or reordering any
-- event breaks the verification of every later one. The application writes an event in the same transaction as the
-- audit event it belongs to (audit_event_id), and the table is append-only.

CREATE TABLE IF NOT EXISTS analysis_custody_events (
    custody_id          BIGSERIAL PRIMARY KEY,
    case_id             VARCHAR(100) NOT NULL,
    sequence_number     INTEGER      NOT NULL CHECK (sequence_number >= 1),
    occurred_at         TIMESTAMPTZ  NOT NULL,         -- set by the application, so the hash covers it
    action_type         VARCHAR(80)  NOT NULL,
    analyst_id          VARCHAR(150) NOT NULL,
    auth_mode           VARCHAR(30)  NOT NULL,
    resource            VARCHAR(255) NOT NULL,
    parameters_sha256   CHAR(64)     NOT NULL,         -- what was asked (the audit event keeps the parameters themselves)
    output_sha256       CHAR(64),                      -- the file released, for report / export events
    result_count        INTEGER,
    outcome             VARCHAR(30)  NOT NULL,
    audit_event_id      BIGINT,                        -- the audit event of the same action
    previous_event_hash CHAR(64),
    event_hash          CHAR(64)     NOT NULL,
    CONSTRAINT analysis_custody_case_seq UNIQUE (case_id, sequence_number),
    CONSTRAINT analysis_custody_first_has_no_previous CHECK ((sequence_number = 1) = (previous_event_hash IS NULL))
);
CREATE INDEX IF NOT EXISTS idx_analysis_custody_case ON analysis_custody_events(case_id, sequence_number);

CREATE OR REPLACE FUNCTION analysis_custody_events_reject_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'analysis_custody_events is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_analysis_custody_append_only ON analysis_custody_events;
CREATE TRIGGER trg_analysis_custody_append_only BEFORE UPDATE OR DELETE ON analysis_custody_events
    FOR EACH ROW EXECUTE FUNCTION analysis_custody_events_reject_change();
DROP TRIGGER IF EXISTS trg_analysis_custody_no_truncate ON analysis_custody_events;
CREATE TRIGGER trg_analysis_custody_no_truncate BEFORE TRUNCATE ON analysis_custody_events
    FOR EACH STATEMENT EXECUTE FUNCTION analysis_custody_events_reject_change();

REVOKE ALL ON analysis_custody_events FROM PUBLIC;
GRANT SELECT, INSERT ON analysis_custody_events TO :"writer";
GRANT USAGE ON SEQUENCE analysis_custody_events_custody_id_seq TO :"writer";
