"""Anomaly detection runs, evidence details and triage (SEC-12, IPDR-09).

* ``anomaly_run``: one row per detection run: model version, analysed range, detectors, parameters
  (JSON) and counts, who started it and when. Runs are records, so the app may only insert them.
* ``anomaly``:
  * ``run_id`` (the run that first produced the detection);
  * ``details`` JSON object (evidence: destinations, period, countries…);
  * triage fields ``triaged_by`` / ``triaged_at`` / ``triage_note`` (status changes are also audited);
  * unique detection key ``(detector, model_version, subject_type, subject_value, feature, window_start)``,
    so re-running the same model over the same data never duplicates a detection or loses its triage state.

Revision ID: 0010_anomaly_runs
Revises: 0009_search_indexes
Create Date: 2026-11-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import ARRAY, JSONB

revision = "0010_anomaly_runs"
down_revision = "0009_search_indexes"
branch_labels = None
depends_on = None


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    op.create_table(
        "anomaly_run",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False),
        sa.Column("time_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("time_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("detectors", ARRAY(sa.String(32)), nullable=False),
        sa.Column("parameters", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("started_by", sa.String(64), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("detections", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("inserted", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anomaly_run")),
        sa.CheckConstraint("time_to > time_from", name=op.f("ck_anomaly_run_range_order")),
        sa.CheckConstraint("finished_at >= started_at", name=op.f("ck_anomaly_run_finish_order")),
        sa.CheckConstraint("detections >= 0 AND inserted >= 0 AND inserted <= detections",
                           name=op.f("ck_anomaly_run_counts")),
        sa.CheckConstraint("jsonb_typeof(parameters) = 'object'", name=op.f("ck_anomaly_run_parameters_object")),
    )
    op.add_column("anomaly", sa.Column("run_id", sa.BigInteger))
    op.add_column("anomaly", sa.Column("details", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.add_column("anomaly", sa.Column("triaged_by", sa.BigInteger))
    op.add_column("anomaly", sa.Column("triaged_at", sa.DateTime(timezone=True)))
    op.add_column("anomaly", sa.Column("triage_note", sa.Text))
    op.create_foreign_key(op.f("fk_anomaly_run_id"), "anomaly", "anomaly_run", ["run_id"], ["id"])
    op.create_foreign_key(op.f("fk_anomaly_triaged_by"), "anomaly", "app_user", ["triaged_by"], ["id"])
    op.create_check_constraint(op.f("ck_anomaly_details_object"), "anomaly", "jsonb_typeof(details) = 'object'")
    op.create_check_constraint(op.f("ck_anomaly_triage_pair"), "anomaly", "(triaged_by IS NULL) = (triaged_at IS NULL)")
    op.create_index("uq_anomaly_detection", "anomaly",
                    ["detector", "model_version", "subject_type", "subject_value", "feature", "window_start"], unique=True)
    op.create_index("ix_anomaly_run_id", "anomaly", ["run_id"])
    _grant("SELECT, INSERT", "anomaly_run")


def downgrade() -> None:
    op.drop_index("ix_anomaly_run_id", table_name="anomaly")
    op.drop_index("uq_anomaly_detection", table_name="anomaly")
    op.drop_constraint(op.f("ck_anomaly_triage_pair"), "anomaly", type_="check")
    op.drop_constraint(op.f("ck_anomaly_details_object"), "anomaly", type_="check")
    op.drop_constraint(op.f("fk_anomaly_triaged_by"), "anomaly", type_="foreignkey")
    op.drop_constraint(op.f("fk_anomaly_run_id"), "anomaly", type_="foreignkey")
    for col in ("triage_note", "triaged_at", "triaged_by", "details", "run_id"):
        op.drop_column("anomaly", col)
    op.drop_table("anomaly_run")
