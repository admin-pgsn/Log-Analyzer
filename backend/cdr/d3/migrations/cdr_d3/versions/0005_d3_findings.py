"""D3 Phase 1: location findings with a two-person review workflow, and analyst notes.

Owner decision P1-B1 (2026-11-08): additive migration for findings, analyst notes and the
review workflow. Migrations 0001-0004 are unchanged.

* ``location_finding``: a SNAPSHOT of a server-computed analysis (common towers, co-location,
  anomalies). Parameters hold no identifier values. Content is immutable for every role; the
  only change is ONE review decision ``pending_review -> accepted | rejected`` with a note, by a
  reviewer who is not the creator (CHECK + trigger); ``reviewed_at`` and ``created_at`` are set
  by the database. No DELETE, no TRUNCATE.
* ``analyst_note``: append-only free text of an analyst for a case, optionally linked to a
  finding of the SAME case (composite foreign key). ``created_at`` set by the database.
* ``d3_app``: SELECT/INSERT on both; UPDATE only of the review columns of a finding.

Revision ID: 0005_d3_findings
Revises: 0004_d3_01
Create Date: 2026-11-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0005_d3_findings"
down_revision: str | Sequence[str] | None = "0004_d3_01"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "d3_app"
CASE_PATTERN = "^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"

TABLES_SQL = f"""
CREATE TABLE cdr_d3.location_finding (
    finding_id uuid NOT NULL,
    case_id varchar(64) NOT NULL,
    analysis_type varchar(32) NOT NULL,
    title varchar(200) NOT NULL,
    parameters jsonb NOT NULL,
    result jsonb NOT NULL,
    rule_version varchar(32) NOT NULL,
    created_by varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    review_status varchar(16) NOT NULL DEFAULT 'pending_review',
    reviewed_by varchar(64),
    reviewed_at timestamptz,
    review_note text,
    CONSTRAINT pk_location_finding PRIMARY KEY (finding_id),
    CONSTRAINT uq_location_finding_finding_id_case_id UNIQUE (finding_id, case_id),
    CONSTRAINT ck_location_finding_case_id_format CHECK (case_id ~ '{CASE_PATTERN}'),
    CONSTRAINT ck_location_finding_analysis_type_valid
        CHECK (analysis_type IN ('common_towers', 'co_location', 'anomalies')),
    CONSTRAINT ck_location_finding_json_objects
        CHECK (jsonb_typeof(parameters) = 'object' AND jsonb_typeof(result) = 'object'),
    CONSTRAINT ck_location_finding_review_status_valid
        CHECK (review_status IN ('pending_review', 'accepted', 'rejected')),
    CONSTRAINT ck_location_finding_review_complete CHECK (
        (review_status = 'pending_review')
        = (reviewed_by IS NULL AND reviewed_at IS NULL AND review_note IS NULL)),
    CONSTRAINT ck_location_finding_reviewer_not_creator
        CHECK (reviewed_by IS NULL OR reviewed_by <> created_by)
);
CREATE INDEX ix_location_finding_case_id_created_at
    ON cdr_d3.location_finding (case_id, created_at);

CREATE TABLE cdr_d3.analyst_note (
    note_id uuid NOT NULL,
    case_id varchar(64) NOT NULL,
    finding_id uuid,
    text text NOT NULL,
    created_by varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_analyst_note PRIMARY KEY (note_id),
    CONSTRAINT fk_analyst_note_finding_id_location_finding
        FOREIGN KEY (finding_id, case_id)
        REFERENCES cdr_d3.location_finding (finding_id, case_id),
    CONSTRAINT ck_analyst_note_case_id_format CHECK (case_id ~ '{CASE_PATTERN}'),
    CONSTRAINT ck_analyst_note_text_length CHECK (char_length(text) BETWEEN 1 AND 4000)
);
CREATE INDEX ix_analyst_note_case_id_created_at ON cdr_d3.analyst_note (case_id, created_at);
"""

GUARDS_SQL = """
CREATE FUNCTION cdr_d3.location_finding_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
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

CREATE FUNCTION cdr_d3.location_finding_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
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

CREATE FUNCTION cdr_d3.analyst_note_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.created_at := now();
    RETURN NEW;
END;
$$;

CREATE FUNCTION cdr_d3.d3_append_only_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: %.% is append-only (% not allowed)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE TRIGGER trg_location_finding_insert_guard BEFORE INSERT
    ON cdr_d3.location_finding FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.location_finding_insert_guard();
CREATE TRIGGER trg_location_finding_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.location_finding FOR EACH ROW EXECUTE FUNCTION cdr_d3.location_finding_guard();
CREATE TRIGGER trg_analyst_note_insert_guard BEFORE INSERT
    ON cdr_d3.analyst_note FOR EACH ROW EXECUTE FUNCTION cdr_d3.analyst_note_insert_guard();
CREATE TRIGGER trg_analyst_note_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.analyst_note FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_append_only_guard();
CREATE TRIGGER trg_location_finding_no_truncate BEFORE TRUNCATE
    ON cdr_d3.location_finding FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();
CREATE TRIGGER trg_analyst_note_no_truncate BEFORE TRUNCATE
    ON cdr_d3.analyst_note FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();
"""

GRANTS_SQL = f"""
REVOKE ALL ON cdr_d3.location_finding, cdr_d3.analyst_note FROM PUBLIC, {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.location_finding TO {APP_ROLE};
GRANT UPDATE (review_status, reviewed_by, review_note) ON cdr_d3.location_finding TO {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.analyst_note TO {APP_ROLE};
"""

DATA_SQL = (
    "SELECT (SELECT count(*) FROM cdr_d3.location_finding)"
    " + (SELECT count(*) FROM cdr_d3.analyst_note)"
)


def upgrade() -> None:
    op.execute(TABLES_SQL)
    op.execute(GUARDS_SQL)
    op.execute(GRANTS_SQL)


def _data_loss_allowed() -> bool:
    from alembic import context

    x_args = context.get_x_argument(as_dictionary=True)
    return (
        x_args.get("allow_data_loss") == "true"
        or context.config.attributes.get("allow_data_loss") is True
    )


def downgrade() -> None:
    rows = op.get_bind().exec_driver_sql(DATA_SQL).scalar()
    if rows and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0005_d3_findings: {rows} finding(s)/note(s) would be "
            "discarded. Re-run with -x allow_data_loss=true only if this loss is authorised."
        )
    op.execute("DROP TABLE cdr_d3.analyst_note")
    op.execute("DROP TABLE cdr_d3.location_finding")
    for function in (
        "d3_append_only_guard",
        "analyst_note_insert_guard",
        "location_finding_guard",
        "location_finding_insert_guard",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS cdr_d3.{function}()")
