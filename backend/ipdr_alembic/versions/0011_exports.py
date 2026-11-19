"""Court-oriented exports (SEC-13, IPDR-11; ARCHITECTURE §7.4).

``exports``: one row per export package. It records:

* who exported, for which case, and the justification and recipient;
* the source query (normalised JSON and its SHA-256), the format and the row count;
* whether identities were masked (and under which unmask grant);
* the package directory, files and hashes;
* the **manifest SHA-256 and its Ed25519 signature** with the signing key's fingerprint.

The table is append-only: UPDATE is rejected by trigger, and the app role has no UPDATE or DELETE grant.

Revision ID: 0011_exports
Revises: 0010_anomaly_runs
Create Date: 2026-11-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0011_exports"
down_revision = "0010_anomaly_runs"
branch_labels = None
depends_on = None

SOURCES = ("flows", "aaa_sessions", "cdrs", "nat_resolution", "subscriber_timeline", "ti_matches", "anomalies")
SHA = "^[0-9a-f]{64}$"


def upgrade() -> None:
    op.create_table(
        "exports",
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("case_id", sa.BigInteger, nullable=False),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("source_type", sa.String(32), nullable=False),
        sa.Column("format", sa.String(8), nullable=False),
        sa.Column("query", JSONB, nullable=False),
        sa.Column("query_sha256", sa.String(64), nullable=False),
        sa.Column("row_count", sa.BigInteger, nullable=False),
        sa.Column("masked", sa.Boolean, nullable=False),
        sa.Column("grant_id", UUID(as_uuid=True)),
        sa.Column("justification", sa.Text, nullable=False),
        sa.Column("recipient", sa.String(200)),
        sa.Column("storage_path", sa.Text, nullable=False),
        sa.Column("files", JSONB, nullable=False),
        sa.Column("manifest_sha256", sa.String(64), nullable=False),
        sa.Column("signature", sa.Text, nullable=False),
        sa.Column("key_fingerprint", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_exports")),
        sa.ForeignKeyConstraint(["case_id"], ["case_links.id"], name=op.f("fk_exports_case_id")),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], name=op.f("fk_exports_created_by")),
        sa.ForeignKeyConstraint(["grant_id"], ["unmask_grants.id"], name=op.f("fk_exports_grant_id")),
        sa.CheckConstraint("source_type IN " + str(SOURCES), name=op.f("ck_exports_source_type")),
        sa.CheckConstraint("format IN ('csv', 'xlsx', 'pdf')", name=op.f("ck_exports_format")),
        sa.CheckConstraint("jsonb_typeof(query) = 'object'", name=op.f("ck_exports_query_object")),
        sa.CheckConstraint("jsonb_typeof(files) = 'array'", name=op.f("ck_exports_files_array")),
        sa.CheckConstraint(f"query_sha256 ~ '{SHA}'", name=op.f("ck_exports_query_sha256_format")),
        sa.CheckConstraint(f"manifest_sha256 ~ '{SHA}'", name=op.f("ck_exports_manifest_sha256_format")),
        sa.CheckConstraint(f"key_fingerprint ~ '{SHA}'", name=op.f("ck_exports_key_fingerprint_format")),
        sa.CheckConstraint("row_count >= 0", name=op.f("ck_exports_row_count_nonneg")),
        sa.CheckConstraint("length(trim(justification)) >= 20", name=op.f("ck_exports_justification_len")),
        sa.CheckConstraint("masked OR grant_id IS NOT NULL", name=op.f("ck_exports_unmasked_needs_grant")),
    )
    op.create_index("ix_exports_case_id", "exports", ["case_id", "created_at"])
    op.execute("CREATE TRIGGER trg_exports_append_only BEFORE UPDATE ON exports FOR EACH ROW "
               "EXECUTE FUNCTION ipdr_reject_modification('export records are append-only')")
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT SELECT, INSERT ON TABLE exports TO "{role}"')


def downgrade() -> None:
    op.drop_table("exports")
