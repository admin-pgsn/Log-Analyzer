-- Shared audit store for Developer 2 in CDR_SOURCE=c01_view mode (S6-B).
-- Apply ONLY to the dedicated audit database, as its owner/DBA - never to Developer 1's database.
-- Same columns as audit_events in migration 002, plus append-only protection.
-- Replace :writer with the login Developer 2 uses (psql -v writer=cdr_d2_audit).

CREATE TABLE IF NOT EXISTS audit_events (
    event_id       BIGSERIAL PRIMARY KEY,
    occurred_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    analyst_id     VARCHAR(150) NOT NULL,
    auth_mode      VARCHAR(30)  NOT NULL,
    case_id        VARCHAR(100),
    action_type    VARCHAR(80)  NOT NULL,
    resource       VARCHAR(255) NOT NULL,
    parameters     JSONB        NOT NULL DEFAULT '{}'::jsonb,
    result_count   INTEGER,
    outcome        VARCHAR(30)  NOT NULL DEFAULT 'success',
    client_ip      VARCHAR(64)
);
CREATE INDEX IF NOT EXISTS idx_audit_case_time ON audit_events(case_id, occurred_at DESC);
CREATE INDEX IF NOT EXISTS idx_audit_analyst   ON audit_events(analyst_id, occurred_at DESC);

CREATE OR REPLACE FUNCTION audit_events_reject_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_events is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_audit_events_append_only ON audit_events;
CREATE TRIGGER trg_audit_events_append_only BEFORE UPDATE OR DELETE ON audit_events
    FOR EACH ROW EXECUTE FUNCTION audit_events_reject_change();
DROP TRIGGER IF EXISTS trg_audit_events_no_truncate ON audit_events;
CREATE TRIGGER trg_audit_events_no_truncate BEFORE TRUNCATE ON audit_events
    FOR EACH STATEMENT EXECUTE FUNCTION audit_events_reject_change();

REVOKE ALL ON audit_events FROM PUBLIC;
GRANT SELECT, INSERT ON audit_events TO :"writer";
GRANT USAGE ON SEQUENCE audit_events_event_id_seq TO :"writer";
