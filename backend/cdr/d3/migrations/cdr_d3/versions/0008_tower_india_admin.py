"""Phase 2D: India administrative attributes on tower versions (additive).

Additive migration ``0008``. Migrations 0001-0007 are unchanged.

* ``cdr_d3.cell_tower_version.telecom_circle`` varchar(64) NULL - licensed service area (circle).
* ``cdr_d3.cell_tower_version.pincode`` char(6) NULL - India PIN code, format only
  (``[1-9][0-9]{5}``); never validated against a postal database.
* India ``state`` is stored in the existing ``province`` column and ``district`` in ``district``.
* Both columns are NULL for every existing (Nepal) row; no data is rewritten. Like every other
  tower-version column they are write-once (a change is a new tower version).
* ``d3_app`` keeps SELECT, INSERT (table-level grant covers the new columns).

Revision ID: 0008_tower_india_admin
Revises: 0007_tower_cell_attribution
Create Date: 2026-11-11
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0008_tower_india_admin"
down_revision: str | Sequence[str] | None = "0007_tower_cell_attribution"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute("ALTER TABLE cdr_d3.cell_tower_version ADD COLUMN telecom_circle varchar(64)")
    op.execute("ALTER TABLE cdr_d3.cell_tower_version ADD COLUMN pincode char(6)")
    op.execute(
        "ALTER TABLE cdr_d3.cell_tower_version ADD CONSTRAINT ck_cell_tower_version_pincode "
        "CHECK (pincode IS NULL OR pincode ~ '^[1-9][0-9]{5}$')"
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
        "SELECT count(*) FROM cdr_d3.cell_tower_version "
        "WHERE telecom_circle IS NOT NULL OR pincode IS NOT NULL"
    ).scalar()
    if known and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0008_tower_india_admin: {known} tower version(s) carry a "
            "telecom circle or PIN code that would be discarded. Re-run with "
            "-x allow_data_loss=true only if this loss is authorised."
        )
    op.execute("ALTER TABLE cdr_d3.cell_tower_version DROP CONSTRAINT ck_cell_tower_version_pincode")
    op.execute("ALTER TABLE cdr_d3.cell_tower_version DROP COLUMN pincode")
    op.execute("ALTER TABLE cdr_d3.cell_tower_version DROP COLUMN telecom_circle")
