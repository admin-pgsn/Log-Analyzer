"""Threat-intel watchlists and subdomain indicators (SEC-23).

* ``ti_indicator.match_subdomains``: a domain indicator written ``*.example.com`` also matches every subdomain
  (``a.example.com``, ``x.y.example.com``) as well as ``example.com`` itself. Only domain indicators may set it.
* ``ti_feed_snapshot.loaded_by``: who created the snapshot (watchlist revisions are created in the web UI).
* ``trg_ti_indicator_guard``: indicators were updatable by the app role (``valid_to`` closes a version when the next
  snapshot arrives) but nothing stopped other changes. Now only ``valid_to`` may change, once, from NULL to a time,
  and indicators can never be deleted, so earlier matches always point at the indicator version that produced them.

Revision ID: 0016_ti_watchlists
Revises: 0015_pgw_cdr
Create Date: 2026-11-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_ti_watchlists"
down_revision = "0015_pgw_cdr"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("ti_indicator", sa.Column("match_subdomains", sa.Boolean, nullable=False,
                                            server_default=sa.text("false")))
    op.create_check_constraint(op.f("ck_ti_indicator_subdomains_domain_only"), "ti_indicator",
                               "NOT match_subdomains OR indicator_type = 'domain'")
    op.add_column("ti_feed_snapshot", sa.Column("loaded_by", sa.String(64), nullable=True))
    op.execute(
        """
        CREATE FUNCTION ipdr_ti_indicator_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'DELETE on table ti_indicator is not allowed: indicator versions are permanent'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF (to_jsonb(NEW) - 'valid_to') IS DISTINCT FROM (to_jsonb(OLD) - 'valid_to') THEN
                RAISE EXCEPTION 'indicator % is immutable except for closing it (valid_to)', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.valid_to IS NOT NULL AND NEW.valid_to IS DISTINCT FROM OLD.valid_to THEN
                RAISE EXCEPTION 'indicator % is already closed', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("CREATE TRIGGER trg_ti_indicator_guard BEFORE UPDATE OR DELETE ON ti_indicator "
               "FOR EACH ROW EXECUTE FUNCTION ipdr_ti_indicator_guard()")


def downgrade() -> None:
    op.execute("DROP TRIGGER trg_ti_indicator_guard ON ti_indicator")
    op.execute("DROP FUNCTION ipdr_ti_indicator_guard()")
    op.drop_column("ti_feed_snapshot", "loaded_by")
    op.drop_constraint(op.f("ck_ti_indicator_subdomains_domain_only"), "ti_indicator", type_="check")
    op.drop_column("ti_indicator", "match_subdomains")
