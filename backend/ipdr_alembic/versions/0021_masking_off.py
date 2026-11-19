"""Exports when masking is switched off (owner decision 2026-11-11, section E10).

Since E10 the module shows full identities without unmask grants by default (``MASKING_ENABLED=false``). An export
made then is unmasked without a grant, which ``ck_exports_unmasked_needs_grant`` (0011) refused. The export record
now states the basis instead:

* ``exports.unmask_basis``: ``masking_off`` when the identities were shown because masking was switched off on the
  server; NULL otherwise (masked, or unmasked under the grant in ``grant_id``);
* ``ck_exports_unmasked_needs_grant``: an unmasked export needs a grant **or** the basis ``masking_off``.

Revision ID: 0021_masking_off
Revises: 0020_batch_delete
Create Date: 2026-11-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0021_masking_off"
down_revision = "0020_batch_delete"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("exports", sa.Column("unmask_basis", sa.String(32)))
    op.create_check_constraint(op.f("ck_exports_unmask_basis_known"), "exports",
                               "unmask_basis IS NULL OR unmask_basis = 'masking_off'")
    op.drop_constraint(op.f("ck_exports_unmasked_needs_grant"), "exports", type_="check")
    op.create_check_constraint(op.f("ck_exports_unmasked_needs_grant"), "exports",
                               "masked OR grant_id IS NOT NULL OR unmask_basis = 'masking_off'")


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text("SELECT count(*) FROM exports WHERE unmask_basis IS NOT NULL")).scalar():
        raise RuntimeError("cannot downgrade below 0021_masking_off: exports made with masking switched off exist")
    op.drop_constraint(op.f("ck_exports_unmasked_needs_grant"), "exports", type_="check")
    op.create_check_constraint(op.f("ck_exports_unmasked_needs_grant"), "exports", "masked OR grant_id IS NOT NULL")
    op.drop_constraint(op.f("ck_exports_unmask_basis_known"), "exports", type_="check")
    op.drop_column("exports", "unmask_basis")
