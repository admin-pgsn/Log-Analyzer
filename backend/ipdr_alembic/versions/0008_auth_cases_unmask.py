"""Authentication support, cases and audited unmask grants (SEC-06).

* ``app_user``: login lockout (``failed_logins``, ``locked_until``) and ``password_changed_at``
  (tokens issued before a password change stop working).
* ``case_links``: local stand-in for the Case Management system (ARCHITECTURE §14.4 EvidenceSink);
  identity-revealing access needs an open case (ARCHITECTURE §7.2).
* ``unmask_grants``: time-boxed (≤ 24 h), justified (≥ 20 characters) permission for one user to see
  unmasked identifiers within one case; optional supervisor approval (never self-approval).
  Only approval and revocation may change a grant, each once; grants are never deleted.

Revision ID: 0008_auth_cases_unmask
Revises: 0007_flow_collection
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision = "0008_auth_cases_unmask"
down_revision = "0007_flow_collection"
branch_labels = None
depends_on = None


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    op.add_column("app_user", sa.Column("failed_logins", sa.SmallInteger, nullable=False, server_default=sa.text("0")))
    op.add_column("app_user", sa.Column("locked_until", sa.DateTime(timezone=True)))
    op.add_column("app_user", sa.Column("password_changed_at", sa.DateTime(timezone=True), nullable=False,
                                        server_default=sa.func.now()))
    op.create_check_constraint(op.f("ck_app_user_failed_logins_range"), "app_user", "failed_logins BETWEEN 0 AND 100")

    op.create_table(
        "case_links",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("case_ref", sa.String(128), nullable=False),
        sa.Column("title", sa.String(300), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default=sa.text("'open'")),
        sa.Column("created_by", sa.BigInteger, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("closed_by", sa.BigInteger),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_case_links")),
        sa.UniqueConstraint("case_ref", name=op.f("uq_case_links_case_ref")),
        sa.ForeignKeyConstraint(["created_by"], ["app_user.id"], name=op.f("fk_case_links_created_by")),
        sa.ForeignKeyConstraint(["closed_by"], ["app_user.id"], name=op.f("fk_case_links_closed_by")),
        sa.CheckConstraint(r"case_ref ~ '^[A-Za-z0-9][A-Za-z0-9._/-]{2,127}$'", name=op.f("ck_case_links_case_ref_format")),
        sa.CheckConstraint("status IN ('open', 'closed')", name=op.f("ck_case_links_status")),
        sa.CheckConstraint("(status = 'closed') = (closed_at IS NOT NULL AND closed_by IS NOT NULL)",
                           name=op.f("ck_case_links_closed_consistent")),
        sa.CheckConstraint("length(trim(title)) > 0", name=op.f("ck_case_links_title_present")),
    )

    op.create_table(
        "unmask_grants",
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("user_id", sa.BigInteger, nullable=False),
        sa.Column("case_id", sa.BigInteger, nullable=False),
        sa.Column("justification", sa.Text, nullable=False),
        sa.Column("requested_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("approved_by", sa.BigInteger),
        sa.Column("approved_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_by", sa.BigInteger),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_unmask_grants")),
        sa.ForeignKeyConstraint(["user_id"], ["app_user.id"], name=op.f("fk_unmask_grants_user_id")),
        sa.ForeignKeyConstraint(["case_id"], ["case_links.id"], name=op.f("fk_unmask_grants_case_id")),
        sa.ForeignKeyConstraint(["approved_by"], ["app_user.id"], name=op.f("fk_unmask_grants_approved_by")),
        sa.ForeignKeyConstraint(["revoked_by"], ["app_user.id"], name=op.f("fk_unmask_grants_revoked_by")),
        sa.CheckConstraint("length(trim(justification)) >= 20", name=op.f("ck_unmask_grants_justification_len")),
        sa.CheckConstraint("expires_at > requested_at AND expires_at <= requested_at + interval '24 hours'",
                           name=op.f("ck_unmask_grants_time_box")),
        sa.CheckConstraint("approved_by IS NULL OR approved_by <> user_id", name=op.f("ck_unmask_grants_no_self_approval")),
        sa.CheckConstraint("(approved_by IS NULL) = (approved_at IS NULL)", name=op.f("ck_unmask_grants_approval_pair")),
        sa.CheckConstraint("(revoked_by IS NULL) = (revoked_at IS NULL)", name=op.f("ck_unmask_grants_revocation_pair")),
    )
    op.create_index("ix_unmask_grants_user_case", "unmask_grants", ["user_id", "case_id", "expires_at"])
    op.execute(
        """
        CREATE FUNCTION ipdr_unmask_grants_guard() RETURNS trigger
        LANGUAGE plpgsql AS $$
        BEGIN
            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'DELETE on table unmask_grants is not allowed: grants are part of the audit record'
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF NEW.id IS DISTINCT FROM OLD.id OR NEW.user_id IS DISTINCT FROM OLD.user_id
               OR NEW.case_id IS DISTINCT FROM OLD.case_id OR NEW.justification IS DISTINCT FROM OLD.justification
               OR NEW.requested_at IS DISTINCT FROM OLD.requested_at OR NEW.expires_at IS DISTINCT FROM OLD.expires_at THEN
                RAISE EXCEPTION 'unmask grant % is immutable except approval and revocation', OLD.id
                    USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.approved_by IS NOT NULL AND (NEW.approved_by IS DISTINCT FROM OLD.approved_by
                                                OR NEW.approved_at IS DISTINCT FROM OLD.approved_at) THEN
                RAISE EXCEPTION 'unmask grant % is already approved', OLD.id USING ERRCODE = 'restrict_violation';
            END IF;
            IF OLD.revoked_by IS NOT NULL AND (NEW.revoked_by IS DISTINCT FROM OLD.revoked_by
                                               OR NEW.revoked_at IS DISTINCT FROM OLD.revoked_at
                                               OR NEW.approved_by IS DISTINCT FROM OLD.approved_by) THEN
                RAISE EXCEPTION 'unmask grant % is revoked', OLD.id USING ERRCODE = 'restrict_violation';
            END IF;
            RETURN NEW;
        END
        $$
        """
    )
    op.execute("CREATE TRIGGER trg_unmask_grants_guard BEFORE UPDATE OR DELETE ON unmask_grants "
               "FOR EACH ROW EXECUTE FUNCTION ipdr_unmask_grants_guard()")
    _grant("SELECT, INSERT, UPDATE", "case_links")
    _grant("SELECT, INSERT, UPDATE", "unmask_grants")


def downgrade() -> None:
    op.drop_table("unmask_grants")
    op.execute("DROP FUNCTION ipdr_unmask_grants_guard()")
    op.drop_table("case_links")
    op.drop_constraint(op.f("ck_app_user_failed_logins_range"), "app_user", type_="check")
    op.drop_column("app_user", "password_changed_at")
    op.drop_column("app_user", "locked_until")
    op.drop_column("app_user", "failed_logins")
