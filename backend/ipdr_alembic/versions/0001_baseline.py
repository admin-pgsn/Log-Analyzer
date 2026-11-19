"""Baseline: empty schema (SEC-01). Tables start in SEC-02.

Revision ID: 0001_baseline
Revises:
Create Date: 2026-11-07
"""
from __future__ import annotations

revision = "0001_baseline"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Intentionally empty: establishes the migration history starting point."""


def downgrade() -> None:
    """Intentionally empty: nothing to undo for the baseline."""
