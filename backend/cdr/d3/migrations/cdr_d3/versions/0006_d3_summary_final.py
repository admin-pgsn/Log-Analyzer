"""D3 Phase 1: finalised investigation summaries (D3-09).

Owner decision O4 (2026-11-08): additive migration ``0006``. Migrations 0001-0005 are unchanged.

* ``summary_final``: an IMMUTABLE snapshot of a server-built D3-09 summary (observed facts,
  derived indicators, system warnings, analyst notes, finding review counts, limitations).
  Several finalised versions per case are allowed: ``version`` is 1, 2, 3 … per case (the
  database refuses any other number; UNIQUE (case_id, version)). Parameters hold no identifier
  values. ``snapshot_sha256`` is the SHA-256 of the canonical JSON of the snapshot.
* The finaliser must not be an author of any analyst note of the case (trigger), in addition to
  the service check. ``finalized_at`` is set by the database. No UPDATE, DELETE or TRUNCATE.
* ``d3_app``: SELECT, INSERT only.

Revision ID: 0006_d3_summary_final
Revises: 0005_d3_findings
Create Date: 2026-11-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0006_d3_summary_final"
down_revision: str | Sequence[str] | None = "0005_d3_findings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "d3_app"
CASE_PATTERN = "^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$"

TABLE_SQL = f"""
CREATE TABLE cdr_d3.summary_final (
    final_id uuid NOT NULL,
    case_id varchar(64) NOT NULL,
    version integer NOT NULL,
    period_from timestamptz NOT NULL,
    period_to timestamptz NOT NULL,
    parameters jsonb NOT NULL,
    snapshot jsonb NOT NULL,
    snapshot_sha256 char(64) NOT NULL,
    rule_version varchar(32) NOT NULL,
    finalized_by varchar(64) NOT NULL,
    finalized_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_summary_final PRIMARY KEY (final_id),
    CONSTRAINT uq_summary_final_case_id_version UNIQUE (case_id, version),
    CONSTRAINT ck_summary_final_case_id_format CHECK (case_id ~ '{CASE_PATTERN}'),
    CONSTRAINT ck_summary_final_version_positive CHECK (version > 0),
    CONSTRAINT ck_summary_final_period_order CHECK (period_from < period_to),
    CONSTRAINT ck_summary_final_json_objects
        CHECK (jsonb_typeof(parameters) = 'object' AND jsonb_typeof(snapshot) = 'object'),
    CONSTRAINT ck_summary_final_sha256_hex CHECK (snapshot_sha256 ~ '^[0-9a-f]{{64}}$')
);
CREATE INDEX ix_summary_final_case_id_finalized_at
    ON cdr_d3.summary_final (case_id, finalized_at);
"""

GUARDS_SQL = """
CREATE FUNCTION cdr_d3.summary_final_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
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

CREATE TRIGGER trg_summary_final_insert_guard BEFORE INSERT
    ON cdr_d3.summary_final FOR EACH ROW EXECUTE FUNCTION cdr_d3.summary_final_insert_guard();
CREATE TRIGGER trg_summary_final_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.summary_final FOR EACH ROW EXECUTE FUNCTION cdr_d3.d3_append_only_guard();
CREATE TRIGGER trg_summary_final_no_truncate BEFORE TRUNCATE
    ON cdr_d3.summary_final FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate();
"""

GRANTS_SQL = f"""
REVOKE ALL ON cdr_d3.summary_final FROM PUBLIC, {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.summary_final TO {APP_ROLE};
"""

DATA_SQL = "SELECT count(*) FROM cdr_d3.summary_final"


def upgrade() -> None:
    op.execute(TABLE_SQL)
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
            f"Refusing to downgrade 0006_d3_summary_final: {rows} finalised summary version(s) "
            "would be discarded. Re-run with -x allow_data_loss=true only if this loss is "
            "authorised."
        )
    op.execute("DROP TABLE cdr_d3.summary_final")
    op.execute("DROP FUNCTION IF EXISTS cdr_d3.summary_final_insert_guard()")
