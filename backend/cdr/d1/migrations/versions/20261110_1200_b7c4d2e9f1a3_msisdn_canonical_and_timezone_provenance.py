"""msisdn canonical values and timezone provenance (IB-2: OPEN-02, OPEN-06)

Additive only (all new columns nullable; existing rows and evidence untouched):
- cdr_records.a_party_canonical, b_party_canonical: rule np-msisdn.v1 (977 + 10-digit mobile)
- cdr_records.msisdn_rule_version: 'np-msisdn.v1' when a canonical value was evaluated
- cdr_records.timestamp_timezone: confirmed IANA zone used for import_timezone values
(+ CHECKs, indexes on case_id/canonical party)

NO BACKFILL: existing rows keep NULL canonical values and NULL timestamp_timezone. A
backfill (re-deriving canonical values from a_party/b_party, and the zone from
source_files.source_timezone) needs separate owner approval and a verified backup.
The timestamp_timezone CHECK is added NOT VALID so existing import_timezone rows (written
before this revision, without the column) are not rejected; new rows are checked.

After upgrading an environment hardened with backend/scripts/db/secure_roles.sql, re-run
that script so the application role keeps its grants on cdr_records.
Downgrade refuses to run if any CDR record has a canonical value or a recorded zone.

THIS REVISION HAS NOT BEEN RUN against any database (IB-2, 2026-11-10).

Revision ID: b7c4d2e9f1a3
Revises: e1ede90aa7cf
Create Date: 2026-11-10 12:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import context, op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b7c4d2e9f1a3'
down_revision: Union[str, Sequence[str], None] = 'e1ede90aa7cf'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

COLUMNS = ("timestamp_timezone", "a_party_canonical", "b_party_canonical", "msisdn_rule_version")
INDEXES = (("a_party_canonical",), ("b_party_canonical",))
CHECKS = (
    ("a_party_canonical", "a_party_canonical ~ '^9779[0-9]{9}$'", True),
    ("b_party_canonical", "b_party_canonical ~ '^9779[0-9]{9}$'", True),
    ("msisdn_rule_version", "msisdn_rule_version IN ('np-msisdn.v1')", True),
    ("msisdn_canonical_has_rule",
     "(a_party_canonical IS NULL AND b_party_canonical IS NULL) OR msisdn_rule_version IS NOT NULL",
     True),
    ("timestamp_timezone_matches_source",
     "(timestamp_timezone IS NOT NULL) = (timestamp_tz_source IS NOT DISTINCT FROM 'import_timezone')",
     False),  # NOT VALID: existing import_timezone rows predate the column
)


def upgrade() -> None:
    """Upgrade schema."""
    for name in COLUMNS:
        op.add_column('cdr_records', sa.Column(name, sa.Text(), nullable=True))
    for (column,) in INDEXES:
        op.create_index(op.f(f'ix_cdr_records_case_id_{column}'), 'cdr_records',
                        ['case_id', column], unique=False)
    for name, condition, validate in CHECKS:
        constraint = op.f(f"ck_cdr_records_{name}")
        if validate:
            op.create_check_constraint(constraint, 'cdr_records', condition)
        else:
            op.execute(sa.text(f'ALTER TABLE cdr_records ADD CONSTRAINT "{constraint}" '
                               f'CHECK ({condition}) NOT VALID'))


def downgrade() -> None:
    """Downgrade schema. Refuses to drop columns once values were recorded."""
    if not context.is_offline_mode():
        used = op.get_bind().execute(sa.text(
            "SELECT EXISTS (SELECT 1 FROM cdr_records WHERE a_party_canonical IS NOT NULL "
            "OR b_party_canonical IS NOT NULL OR timestamp_timezone IS NOT NULL)")).scalar_one()
        if used:
            raise RuntimeError("Refusing to downgrade: canonical MSISDN values or confirmed "
                               "timezones are recorded and would be discarded.")
    for name, _, _ in CHECKS:
        op.drop_constraint(op.f(f"ck_cdr_records_{name}"), 'cdr_records', type_="check")
    for (column,) in INDEXES:
        op.drop_index(op.f(f'ix_cdr_records_case_id_{column}'), table_name='cdr_records')
    for name in reversed(COLUMNS):
        op.drop_column('cdr_records', name)
