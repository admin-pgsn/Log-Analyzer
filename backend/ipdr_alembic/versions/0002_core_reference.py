"""Core reference schema: btree_gist, shared guard function, operators, users and roles (SEC-02).

Revision ID: 0002_core_reference
Revises: 0001_baseline
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0002_core_reference"
down_revision = "0001_baseline"
branch_labels = None
depends_on = None

ROLES = (
    ("viewer", "Read-only access to masked analysis results"),
    ("analyst", "Search and analyse IPDR data; identities masked by default"),
    ("investigator", "Analyst rights plus case-scoped, audited unmasking and NAT attribution"),
    ("supervisor", "Investigator rights plus approval of unmask requests and exports"),
    ("admin", "User, operator and configuration management; no access to subscriber data"),
    ("auditor", "Read-only access to audit records only"),
)


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]  # validated in env.py
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    # Trusted extension: the database owner may create it without superuser rights.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")

    # Shared trigger function for append-only tables. TG_ARGV[0] explains the rule to the caller.
    op.execute(
        """
        CREATE FUNCTION ipdr_reject_modification() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            RAISE EXCEPTION '% on table % is not allowed: %', TG_OP, TG_TABLE_NAME, TG_ARGV[0]
                USING ERRCODE = 'restrict_violation';
        END
        $$
        """
    )

    op.create_table(
        "operators",
        sa.Column("id", sa.SmallInteger, sa.Identity(always=False), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("operator_type", sa.String(16), nullable=False),
        sa.Column("mcc", sa.String(3)),
        sa.Column("mnc", sa.String(3)),
        sa.Column("timezone", sa.String(64), nullable=False, server_default=sa.text("'Asia/Kathmandu'")),
        sa.Column("clock_skew_tolerance_ms", sa.Integer, nullable=False, server_default=sa.text("2000")),
        sa.Column("active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_operators")),
        sa.UniqueConstraint("code", name=op.f("uq_operators_code")),
        sa.CheckConstraint(r"code ~ '^[A-Z0-9_]{2,32}$'", name=op.f("ck_operators_code_format")),
        sa.CheckConstraint("operator_type IN ('mobile', 'fixed', 'isp')", name=op.f("ck_operators_operator_type")),
        sa.CheckConstraint(r"mcc IS NULL OR mcc ~ '^[0-9]{3}$'", name=op.f("ck_operators_mcc_format")),
        sa.CheckConstraint(r"mnc IS NULL OR mnc ~ '^[0-9]{2,3}$'", name=op.f("ck_operators_mnc_format")),
        sa.CheckConstraint("clock_skew_tolerance_ms BETWEEN 0 AND 600000", name=op.f("ck_operators_clock_skew_range")),
    )

    app_role = op.create_table(
        "app_role",
        sa.Column("id", sa.SmallInteger, sa.Identity(always=False), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("description", sa.Text, nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_role")),
        sa.UniqueConstraint("code", name=op.f("uq_app_role_code")),
        sa.CheckConstraint(
            "code IN " + str(tuple(code for code, _ in ROLES)), name=op.f("ck_app_role_code_known")
        ),
    )
    op.bulk_insert(app_role, [{"code": code, "description": desc} for code, desc in ROLES])

    op.create_table(
        "app_user",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("password_hash", sa.Text, nullable=False),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("last_login_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_app_user")),
        sa.UniqueConstraint("username", name=op.f("uq_app_user_username")),
        sa.CheckConstraint(r"username ~ '^[a-z0-9._-]{3,64}$'", name=op.f("ck_app_user_username_format")),
        sa.CheckConstraint(r"password_hash LIKE '$argon2id$%'", name=op.f("ck_app_user_password_hash_argon2id")),
    )

    op.create_table(
        "user_role",
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("role_id", sa.SmallInteger, nullable=False),
        sa.Column("granted_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("granted_by", sa.BigInteger),
        sa.PrimaryKeyConstraint("user_id", "role_id", name=op.f("pk_user_role")),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], name=op.f("fk_user_role_user_id"), ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["role_id"], ["app_role.id"], name=op.f("fk_user_role_role_id"), ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["granted_by"], ["app_user.id"], name=op.f("fk_user_role_granted_by")),
    )
    op.create_index("ix_user_role_role_id", "user_role", ["role_id"])

    # Runtime privileges (least privilege; no DELETE on users: deactivate instead).
    _grant("SELECT, INSERT, UPDATE", "operators")
    _grant("SELECT", "app_role")
    _grant("SELECT, INSERT, UPDATE", "app_user")
    _grant("SELECT, INSERT, DELETE", "user_role")


def downgrade() -> None:
    op.drop_table("user_role")
    op.drop_table("app_user")
    op.drop_table("app_role")
    op.drop_table("operators")
    op.execute("DROP FUNCTION ipdr_reject_modification()")
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
