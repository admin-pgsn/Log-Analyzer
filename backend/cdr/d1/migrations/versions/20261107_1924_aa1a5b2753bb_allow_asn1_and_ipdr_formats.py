"""allow asn1 and ipdr formats

Widens two CHECK constraints (no data change): source_files.file_format and
import_batches.format_override now also accept 'asn1' and 'ipdr'. Downgrade refuses to
run while any file or import uses the new formats.

Revision ID: aa1a5b2753bb
Revises: e0311eeec357
Create Date: 2026-11-07 19:24:48.164339+00:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'aa1a5b2753bb'
down_revision: Union[str, Sequence[str], None] = 'e0311eeec357'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


OLD = "('csv', 'xls', 'xlsx', 'xml')"
NEW = "('csv', 'xls', 'xlsx', 'xml', 'asn1', 'ipdr')"
CHECKS = (("source_files", "file_format", "file_format"), ("import_batches", "format_override", "format_override"))


def _replace(values: str) -> None:
    for table, name, column in CHECKS:
        op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, f"{column} IN {values}")


def upgrade() -> None:
    """Upgrade schema."""
    _replace(NEW)


def downgrade() -> None:
    """Downgrade schema."""
    if not context.is_offline_mode():
        used = op.get_bind().execute(sa.text(
            "SELECT EXISTS (SELECT 1 FROM source_files WHERE file_format IN ('asn1','ipdr')) "
            "OR EXISTS (SELECT 1 FROM import_batches WHERE format_override IN ('asn1','ipdr'))")).scalar_one()
        if used:
            raise RuntimeError("Refusing to downgrade: asn1/ipdr files or imports exist.")
    _replace(OLD)
