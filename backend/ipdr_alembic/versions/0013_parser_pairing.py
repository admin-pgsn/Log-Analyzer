"""Paired formats in parser definitions (SEC-18, Stage 2 part 2; ARCHITECTURE X-16).

``parser_definition`` may now target ``nat_translation`` (CGNAT ALLOC/RELEASE) and ``aaa_session`` (RADIUS
Start/Interim/Stop), and use the ``attribute_blocks`` layout (FreeRADIUS detail). No other schema change.

Revision ID: 0013_parser_pairing
Revises: 0012_parser_definitions
Create Date: 2026-11-08
"""
from __future__ import annotations

from alembic import op

revision = "0013_parser_pairing"
down_revision = "0012_parser_definitions"
branch_labels = None
depends_on = None

OLD_TARGETS, NEW_TARGETS = "('ipdr_flow', 'cdr_record')", "('ipdr_flow', 'cdr_record', 'nat_translation', 'aaa_session')"
OLD_FORMATS, NEW_FORMATS = "('delimited', 'regex', 'json_lines')", "('delimited', 'regex', 'json_lines', 'attribute_blocks')"


def _set(targets: str, formats: str) -> None:
    for name, column, values in (("ck_parser_definition_target_table", "target_table", targets),
                                 ("ck_parser_definition_format", "format", formats)):
        op.drop_constraint(op.f(name), "parser_definition", type_="check")
        op.create_check_constraint(op.f(name), "parser_definition", f"{column} IN {values}")


def upgrade() -> None:
    _set(NEW_TARGETS, NEW_FORMATS)


def downgrade() -> None:
    _set(OLD_TARGETS, OLD_FORMATS)      # fails if paired definitions exist: they are permanent records
