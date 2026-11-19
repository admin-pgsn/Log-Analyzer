"""Indexes for the advanced search API (SEC-08, IPDR-10).

* ``pg_trgm`` (a trusted extension, so the schema owner can create it) and a partial GIN trigram index
  on ``ipdr_flow.dst_domain``: serves wildcard domain search (``*.example.net`` →
  ``dst_domain LIKE '%.example.net'``), which a btree cannot.
* A partial btree on ``(dst_domain, session_start)`` for exact domain search in time order.
* ``aaa_session (imei, acct_start)``: IMEI search over AAA sessions (device-swap questions);
  MSISDN and IMSI already had indexes (0004).

Indexes created on the partitioned parent are created on every existing and future partition.
No table, grant or data changes.

Revision ID: 0009_search_indexes
Revises: 0008_auth_cases_unmask
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0009_search_indexes"
down_revision = "0008_auth_cases_unmask"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS pg_trgm")
    op.create_index("ix_ipdr_flow_dst_domain", "ipdr_flow", ["dst_domain", "session_start"],
                    postgresql_where=sa.text("dst_domain IS NOT NULL"))
    op.create_index("ix_ipdr_flow_dst_domain_trgm", "ipdr_flow", ["dst_domain"], postgresql_using="gin",
                    postgresql_ops={"dst_domain": "gin_trgm_ops"}, postgresql_where=sa.text("dst_domain IS NOT NULL"))
    op.create_index("ix_aaa_session_imei", "aaa_session", ["imei", "acct_start"],
                    postgresql_where=sa.text("imei IS NOT NULL"))


def downgrade() -> None:
    op.drop_index("ix_aaa_session_imei", table_name="aaa_session")
    op.drop_index("ix_ipdr_flow_dst_domain_trgm", table_name="ipdr_flow")
    op.drop_index("ix_ipdr_flow_dst_domain", table_name="ipdr_flow")
    op.execute("DROP EXTENSION IF EXISTS pg_trgm")
