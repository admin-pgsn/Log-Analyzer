"""XML parser definitions can be stored (demo readiness fix for SEC-D2; ARCHITECTURE X-16).

SEC-D2 added the ``xml`` layout to the parser-builder engine (``app.ingest.declarative.FORMATS``) and its preview, but
not to the ``ck_parser_definition_format`` CHECK of ``parser_definition``: publishing an XML definition failed with a
constraint violation (HTTP 500). This revision widens the CHECK to the engine's formats. No other schema change.

Revision ID: 0018_parser_xml
Revises: 0017_india
Create Date: 2026-11-10
"""
from __future__ import annotations

from alembic import op

revision = "0018_parser_xml"
down_revision = "0017_india"
branch_labels = None
depends_on = None

OLD = "('delimited', 'regex', 'json_lines', 'attribute_blocks')"
NEW = "('delimited', 'regex', 'json_lines', 'attribute_blocks', 'xml')"


def _set(formats: str) -> None:
    op.drop_constraint(op.f("ck_parser_definition_format"), "parser_definition", type_="check")
    op.create_check_constraint(op.f("ck_parser_definition_format"), "parser_definition", f"format IN {formats}")


def upgrade() -> None:
    _set(NEW)


def downgrade() -> None:
    _set(OLD)       # fails if XML definitions exist: they are permanent records
