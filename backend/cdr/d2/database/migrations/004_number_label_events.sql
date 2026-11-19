-- Analyst labels for Developer 2 in legacy mode (CDR_SOURCE=cdr_records): same table, kept in Developer 2's own database.

CREATE TABLE IF NOT EXISTS number_label_events (
    label_event_id BIGSERIAL PRIMARY KEY,
    occurred_at    TIMESTAMPTZ  NOT NULL DEFAULT NOW(),
    case_id        VARCHAR(100) NOT NULL,
    number         VARCHAR(40)  NOT NULL,           -- canonical number under the active MSISDN rule
    label          VARCHAR(30),                     -- NULL = the label was cleared
    note           VARCHAR(500),
    set_by         VARCHAR(150) NOT NULL,
    auth_mode      VARCHAR(30)  NOT NULL,
    CONSTRAINT number_label_events_label CHECK (label IS NULL OR label IN ('suspect', 'associate', 'person_of_interest'))
);
CREATE INDEX IF NOT EXISTS idx_number_label_case_number ON number_label_events(case_id, number, label_event_id DESC);

-- Append-only: the current label of a number is its latest event; history is never rewritten.
CREATE OR REPLACE FUNCTION number_label_events_reject_change() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'number_label_events is append-only (% rejected)', TG_OP USING ERRCODE = 'integrity_constraint_violation';
END;
$$ LANGUAGE plpgsql;

DROP TRIGGER IF EXISTS trg_number_label_events_append_only ON number_label_events;
CREATE TRIGGER trg_number_label_events_append_only BEFORE UPDATE OR DELETE ON number_label_events
    FOR EACH ROW EXECUTE FUNCTION number_label_events_reject_change();
DROP TRIGGER IF EXISTS trg_number_label_events_no_truncate ON number_label_events;
CREATE TRIGGER trg_number_label_events_no_truncate BEFORE TRUNCATE ON number_label_events
    FOR EACH STATEMENT EXECUTE FUNCTION number_label_events_reject_change();
