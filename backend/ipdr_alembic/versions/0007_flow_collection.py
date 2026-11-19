"""Flow collection support (SEC-05): operator subscriber networks and persisted NetFlow v9 / IPFIX templates.

* ``operators.subscriber_networks``: the operator's subscriber address space. Unidirectional flow
  records are oriented with it (which endpoint is the subscriber, upload vs download).
* ``flow_template``: templates received from exporters. Data records often arrive in a later batch
  than their template (templates are refreshed periodically), and a retried batch must decode the
  same way, so templates are stored, append-only, with the batch and time they were received.

Revision ID: 0007_flow_collection
Revises: 0006_ingest_retry
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import ARRAY, CIDR, INET, JSONB, UUID

revision = "0007_flow_collection"
down_revision = "0006_ingest_retry"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("operators", sa.Column("subscriber_networks", ARRAY(CIDR), nullable=False,
                                         server_default=sa.text("'{}'::cidr[]")))
    op.create_table(
        "flow_template",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("protocol", sa.String(8), nullable=False),
        sa.Column("exporter_ip", INET, nullable=False),
        sa.Column("domain_id", sa.BigInteger, nullable=False),
        sa.Column("template_id", sa.Integer, nullable=False),
        sa.Column("is_options", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("fields", JSONB, nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ingest_batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_record_ref", sa.String(200), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_flow_template")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f("fk_flow_template_operator_id")),
        sa.ForeignKeyConstraint(["ingest_batch_id"], ["ingest_batches.id"],
                                name=op.f("fk_flow_template_ingest_batch_id")),
        sa.CheckConstraint("protocol IN ('nfv9', 'ipfix')", name=op.f("ck_flow_template_protocol")),
        sa.CheckConstraint("template_id BETWEEN 256 AND 65535", name=op.f("ck_flow_template_template_id_range")),
        sa.CheckConstraint("domain_id BETWEEN 0 AND 4294967295", name=op.f("ck_flow_template_domain_id_range")),
        sa.CheckConstraint("jsonb_typeof(fields) = 'array' AND jsonb_array_length(fields) > 0",
                           name=op.f("ck_flow_template_fields_array")),
    )
    op.create_index("ix_flow_template_lookup", "flow_template",
                    ["operator_id", "protocol", "exporter_ip", "domain_id", "template_id", "received_at"])
    op.execute(
        "CREATE TRIGGER trg_flow_template_append_only BEFORE UPDATE ON flow_template FOR EACH ROW "
        "EXECUTE FUNCTION ipdr_reject_modification('templates are append-only; a changed template is a new row')"
    )
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT SELECT, INSERT ON TABLE flow_template TO "{role}"')


def downgrade() -> None:
    op.drop_table("flow_template")
    op.drop_column("operators", "subscriber_networks")
