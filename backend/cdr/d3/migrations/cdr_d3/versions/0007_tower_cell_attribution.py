"""S6-B: tower master data owns the cell attribution (approved decision 1, 2026-11-10).

Additive migration ``0007``. Migrations 0001-0006 are unchanged.

* ``cdr_d3.cell_tower_version.cell_attribution``: whose location the cell describes for a CDR
  event served by this cell: ``a_party``, ``b_party`` or ``unknown`` (default). The column is
  write-once like every other tower-version column (existing guard compares the whole row), so a
  change of attribution is a new tower version.
* Developer 1 does not supply MCC/MNC or attribution (OPEN-04/OPEN-09); D3 resolves raw cell
  references against this table.
* ``d3_app`` keeps SELECT, INSERT on the table (table-level grant covers the new column).

Revision ID: 0007_tower_cell_attribution
Revises: 0006_d3_summary_final
Create Date: 2026-11-10
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0007_tower_cell_attribution"
down_revision: str | Sequence[str] | None = "0006_d3_summary_final"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE cdr_d3.cell_tower_version "
        "ADD COLUMN cell_attribution varchar(8) NOT NULL DEFAULT 'unknown'"
    )
    op.execute(
        "ALTER TABLE cdr_d3.cell_tower_version ADD CONSTRAINT ck_cell_tower_version_attribution "
        "CHECK (cell_attribution IN ('a_party', 'b_party', 'unknown'))"
    )


def _data_loss_allowed() -> bool:
    from alembic import context

    x_args = context.get_x_argument(as_dictionary=True)
    return (
        x_args.get("allow_data_loss") == "true"
        or context.config.attributes.get("allow_data_loss") is True
    )


def downgrade() -> None:
    known = op.get_bind().exec_driver_sql(
        "SELECT count(*) FROM cdr_d3.cell_tower_version WHERE cell_attribution <> 'unknown'"
    ).scalar()
    if known and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0007_tower_cell_attribution: {known} tower version(s) carry an "
            "attribution that would be discarded. Re-run with -x allow_data_loss=true only if this "
            "loss is authorised."
        )
    op.execute("ALTER TABLE cdr_d3.cell_tower_version DROP CONSTRAINT ck_cell_tower_version_attribution")
    op.execute("ALTER TABLE cdr_d3.cell_tower_version DROP COLUMN cell_attribution")
