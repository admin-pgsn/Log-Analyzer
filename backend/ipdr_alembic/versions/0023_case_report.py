"""Exports may be a formal case report (owner request 2026-11-12, section E18).

``exports.source_type`` gains ``case_report``: a short end-to-end IPDR analysis report on one person (PDF or XLSX,
chosen sections), signed and verified like every other export package. Nothing else changes.

Downgrade refuses while case-report exports exist (export records are permanent evidence).

Revision ID: 0023_case_report
Revises: 0022_remove_parsers_watchlists
Create Date: 2026-11-12
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0023_case_report"
down_revision = "0022_remove_parsers_watchlists"
branch_labels = None
depends_on = None

SOURCES_0011 = ("flows", "aaa_sessions", "cdrs", "nat_resolution", "subscriber_timeline", "ti_matches", "anomalies")
SOURCES_0023 = SOURCES_0011 + ("case_report",)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_exports_source_type"), "exports", type_="check")
    op.create_check_constraint(op.f("ck_exports_source_type"), "exports", "source_type IN " + str(SOURCES_0023))


def downgrade() -> None:
    n = op.get_bind().execute(sa.text("SELECT count(*) FROM exports WHERE source_type = 'case_report'")).scalar()
    if n:
        raise RuntimeError(f"{n} case-report export(s) exist; export records are permanent, downgrade refused")
    op.drop_constraint(op.f("ck_exports_source_type"), "exports", type_="check")
    op.create_check_constraint(op.f("ck_exports_source_type"), "exports", "source_type IN " + str(SOURCES_0011))
