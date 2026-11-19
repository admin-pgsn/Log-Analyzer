"""Second login factor (SEC-19, ARCHITECTURE X-02).

* ``app_user``: ``mfa_secret`` (AES-GCM encrypted TOTP secret), ``mfa_pending_secret`` (enrolment in progress),
  ``mfa_enabled_at``, ``mfa_last_step`` (last accepted 30-second step: replay protection). A secret exists exactly
  when MFA is enabled.
* ``mfa_recovery_code``: Argon2id hashes of one-time recovery codes, marked used or revoked (never deleted).

Signed audit checkpoints (also SEC-19) are files outside the database and need no schema change.

Revision ID: 0014_mfa
Revises: 0013_parser_pairing
Create Date: 2026-11-08
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0014_mfa"
down_revision = "0013_parser_pairing"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("app_user", sa.Column("mfa_secret", sa.Text))
    op.add_column("app_user", sa.Column("mfa_pending_secret", sa.Text))
    op.add_column("app_user", sa.Column("mfa_enabled_at", sa.DateTime(timezone=True)))
    op.add_column("app_user", sa.Column("mfa_last_step", sa.BigInteger))
    op.create_check_constraint(op.f("ck_app_user_mfa_secret_iff_enabled"), "app_user",
                               "(mfa_secret IS NULL) = (mfa_enabled_at IS NULL)")
    op.create_table(
        "mfa_recovery_code",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("code_hash", sa.Text, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("used_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_mfa_recovery_code")),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], name=op.f("fk_mfa_recovery_code_user_id")),
        sa.CheckConstraint("code_hash LIKE '$argon2id$%'", name=op.f("ck_mfa_recovery_code_hash_argon2id")),
        sa.CheckConstraint("used_at IS NULL OR revoked_at IS NULL", name=op.f("ck_mfa_recovery_code_used_or_revoked")),
    )
    op.create_index("ix_mfa_recovery_code_user_id", "mfa_recovery_code", ["user_id"])
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT SELECT, INSERT, UPDATE ON TABLE mfa_recovery_code TO "{role}"')


def downgrade() -> None:
    op.drop_table("mfa_recovery_code")
    op.drop_constraint(op.f("ck_app_user_mfa_secret_iff_enabled"), "app_user", type_="check")
    for col in ("mfa_last_step", "mfa_enabled_at", "mfa_pending_secret", "mfa_secret"):
        op.drop_column("app_user", col)
