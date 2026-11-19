-- =====================================================================
-- Developer 2 – Migration 003 (ADDITIVE ONLY – safe to re-run)
-- IB-3 (2026-11-10): shared Nepal phone rule np-msisdn.v1 (OPEN-02)
--
-- NOT APPLIED. Written for owner review; scripts/apply_migrations.py applies
-- every file in this folder in name order, so do not run it against a shared
-- or Developer 1 database (integration freeze rule, DATABASE_CONFLICTS §5).
--
-- * No table is dropped, no existing column is altered, no row is changed.
-- * a_party / b_party (the original values) are untouched and stay the display values.
-- * The India-era a_party_norm / b_party_norm columns are left in place but are no
--   longer read by the application (deprecated; drop only by a later owner decision).
-- * Adding STORED generated columns rewrites cdr_records once (existing rows get their
--   canonical values computed from a_party / b_party). Plan the run with the DBA.
-- =====================================================================

-- ---------------------------------------------------------------------
-- 1. Rule np-msisdn.v1 as an IMMUTABLE function (same rule as Developer 1
--    app/services/msisdn_rule.py and Developer 2 app/utils/phone.py).
--    Canonical: digits only, starting 977. Anything else: NULL (never guessed).
-- ---------------------------------------------------------------------
CREATE OR REPLACE FUNCTION np_msisdn_v1(raw text) RETURNS text
LANGUAGE sql IMMUTABLE PARALLEL SAFE RETURNS NULL ON NULL INPUT AS $$
    SELECT CASE
        WHEN c ~ '^\+9779[0-9]{9}$' THEN substr(c, 2)
        WHEN c ~ '^009779[0-9]{9}$' THEN substr(c, 3)
        WHEN c ~ '^9779[0-9]{9}$' THEN c
        WHEN c ~ '^9[0-9]{9}$' THEN '977' || c
        WHEN c ~ '^09[0-9]{9}$' THEN '9779' || substr(c, 3)
    END
    FROM (SELECT regexp_replace(btrim(raw), '[[:space:]().-]', '', 'g') AS c) AS cleaned
$$;

-- ---------------------------------------------------------------------
-- 2. Canonical party numbers (generated; NULL when no canonical value exists).
-- ---------------------------------------------------------------------
ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS a_party_canonical VARCHAR(13)
    GENERATED ALWAYS AS (np_msisdn_v1(a_party)) STORED;

ALTER TABLE cdr_records
    ADD COLUMN IF NOT EXISTS b_party_canonical VARCHAR(13)
    GENERATED ALWAYS AS (np_msisdn_v1(b_party)) STORED;

-- ---------------------------------------------------------------------
-- 3. Case-scoped indexes for canonical number filters.
-- ---------------------------------------------------------------------
CREATE INDEX IF NOT EXISTS idx_cdr_case_a_canonical ON cdr_records(case_id, a_party_canonical, event_timestamp);
CREATE INDEX IF NOT EXISTS idx_cdr_case_b_canonical ON cdr_records(case_id, b_party_canonical, event_timestamp);
