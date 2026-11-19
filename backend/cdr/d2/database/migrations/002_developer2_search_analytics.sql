-- =====================================================================
-- Developer 2 – Search & Communication Analysis
-- Migration 002 (ADDITIVE ONLY – safe to re-run)
--
-- * No table is dropped, no existing column is altered, no row is changed.
-- * Adds provenance / normalisation columns, case-scoped indexes and the
--   audit_events table used by the search and analytics APIs.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Normalised party numbers (generated, so the original a_party/b_party
--    values are never modified). Used to avoid duplicate graph nodes for
--    +91 / 0 / spaced variants of the same number. Alphanumeric senders
--    (e.g. "VM-BANKSMS") are kept as upper-cased text.
-- ---------------------------------------------------------------------
ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS a_party_norm VARCHAR(40)
    GENERATED ALWAYS AS (
        CASE
            WHEN a_party ~ '[A-Za-z]' THEN upper(btrim(a_party))
            WHEN length(regexp_replace(a_party, '\D', '', 'g')) = 12
                 AND left(regexp_replace(a_party, '\D', '', 'g'), 2) = '91'
                THEN right(regexp_replace(a_party, '\D', '', 'g'), 10)
            WHEN length(regexp_replace(a_party, '\D', '', 'g')) = 11
                 AND left(regexp_replace(a_party, '\D', '', 'g'), 1) = '0'
                THEN right(regexp_replace(a_party, '\D', '', 'g'), 10)
            WHEN regexp_replace(a_party, '\D', '', 'g') = '' THEN btrim(a_party)
            ELSE regexp_replace(a_party, '\D', '', 'g')
        END
    ) STORED;

ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS b_party_norm VARCHAR(40)
    GENERATED ALWAYS AS (
        CASE
            WHEN b_party ~ '[A-Za-z]' THEN upper(btrim(b_party))
            WHEN length(regexp_replace(b_party, '\D', '', 'g')) = 12
                 AND left(regexp_replace(b_party, '\D', '', 'g'), 2) = '91'
                THEN right(regexp_replace(b_party, '\D', '', 'g'), 10)
            WHEN length(regexp_replace(b_party, '\D', '', 'g')) = 11
                 AND left(regexp_replace(b_party, '\D', '', 'g'), 1) = '0'
                THEN right(regexp_replace(b_party, '\D', '', 'g'), 10)
            WHEN regexp_replace(b_party, '\D', '', 'g') = '' THEN btrim(b_party)
            ELSE regexp_replace(b_party, '\D', '', 'g')
        END
    ) STORED;

-- ---------------------------------------------------------------------
-- 2. Optional end timestamp. Only populated when the operator source
--    supplies it – it is NEVER derived from start + duration.
-- ---------------------------------------------------------------------
ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS end_timestamp TIMESTAMPTZ NULL;

-- ---------------------------------------------------------------------
-- 3. Original source row, exactly as received (all values as text).
--    Lets analysts see the unmodified evidence (e.g. "Outgoing" before
--    upper-casing, the timestamp text before timezone interpretation).
-- ---------------------------------------------------------------------
ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS source_row JSONB NULL;

-- ---------------------------------------------------------------------
-- 4. Case-scoped indexes for the search / analytics access paths.
-- ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_cdr_case_a_norm   ON cdr_records(case_id, a_party_norm, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_cdr_case_b_norm   ON cdr_records(case_id, b_party_norm, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_cdr_case_imei     ON cdr_records(case_id, imei);
CREATE INDEX IF NOT EXISTS idx_cdr_case_imsi     ON cdr_records(case_id, imsi);
CREATE INDEX IF NOT EXISTS idx_cdr_case_tower    ON cdr_records(case_id, tower_id);
CREATE INDEX IF NOT EXISTS idx_cdr_case_lac      ON cdr_records(case_id, lac);
CREATE INDEX IF NOT EXISTS idx_cdr_case_calltype ON cdr_records(case_id, call_type);

-- ---------------------------------------------------------------------
-- 5. Audit trail of analyst actions (searches, analytics, graph
--    generation, record access, exports, access denials).
--    Append-only from the application's point of view.
-- ---------------------------------------------------------------------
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
