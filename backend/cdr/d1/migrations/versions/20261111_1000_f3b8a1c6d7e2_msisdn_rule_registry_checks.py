"""msisdn rule registry: allow np-msisdn.v1 and in-msisdn.v1 (India migration Phase 2A)

Widens three CHECK constraints on cdr_records. No column is added or changed, no row is
rewritten, and the c01.v1 view (cdr_contract.cdr_records_v1) is not touched:

- msisdn_rule_version: IN ('np-msisdn.v1')  ->  IN ('np-msisdn.v1', 'in-msisdn.v1')
- a_party_canonical / b_party_canonical: the canonical pattern now depends on the row's own
  rule version. np-msisdn.v1 rows keep '^9779[0-9]{9}$' (Nepal, legacy); in-msisdn.v1 rows
  must match '^91[6-9][0-9]{9}$' (India). A value is never valid under the other rule.

Existing Nepal rows satisfy the new constraints as they are (same pattern, same version), so
nothing is backfilled or relabelled. The new constraints are added NOT VALID and then
VALIDATEd, which scans the table without blocking writes.

Downgrade protection: the downgrade raises (inside PostgreSQL, so it also protects an offline
rendered script) when any row carries a rule other than np-msisdn.v1 or an India canonical
value, because restoring the Nepal-only constraints would otherwise make those rows invalid
or silently discard the protection.

THIS REVISION HAS BEEN RUN ONLY against the isolated test database cdr_integration_test
(Docker :55470) after a dump. It has not been run against any other database.

Revision ID: f3b8a1c6d7e2
Revises: d5f2a7c9b310
Create Date: 2026-11-11 10:00:00.000000+00:00

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f3b8a1c6d7e2'
down_revision: Union[str, Sequence[str], None] = 'd5f2a7c9b310'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "cdr_records"
RULES_NEW = "('np-msisdn.v1', 'in-msisdn.v1')"
RULES_OLD = "('np-msisdn.v1')"
NEPAL_PATTERN = "^9779[0-9]{9}$"
INDIA_PATTERN = "^91[6-9][0-9]{9}$"


def _canonical_new(column: str) -> str:
    return (f"{column} IS NULL "
            f"OR (msisdn_rule_version = 'np-msisdn.v1' AND {column} ~ '{NEPAL_PATTERN}') "
            f"OR (msisdn_rule_version = 'in-msisdn.v1' AND {column} ~ '{INDIA_PATTERN}')")


def _canonical_old(column: str) -> str:
    return f"{column} ~ '{NEPAL_PATTERN}'"


# (constraint name, new condition, old condition)
CHECKS = (
    ("msisdn_rule_version", f"msisdn_rule_version IN {RULES_NEW}",
     f"msisdn_rule_version IN {RULES_OLD}"),
    ("a_party_canonical", _canonical_new("a_party_canonical"), _canonical_old("a_party_canonical")),
    ("b_party_canonical", _canonical_new("b_party_canonical"), _canonical_old("b_party_canonical")),
)

# True when a row exists that only the widened constraints allow.
INDIA_ROWS_EXIST = (
    f"SELECT 1 FROM {TABLE} WHERE (msisdn_rule_version IS NOT NULL "
    "AND msisdn_rule_version <> 'np-msisdn.v1') "
    f"OR a_party_canonical ~ '{INDIA_PATTERN}' OR b_party_canonical ~ '{INDIA_PATTERN}' LIMIT 1"
)
DOWNGRADE_GUARD = (
    "DO $guard$ BEGIN "
    f"IF EXISTS ({INDIA_ROWS_EXIST}) THEN "
    "RAISE EXCEPTION 'Refusing to downgrade: cdr_records holds in-msisdn.v1 (India) rows that "
    "the Nepal-only constraints would reject. Archive or remove them deliberately first.'; "
    "END IF; END $guard$"
)


def _name(name: str) -> str:
    return op.f(f"ck_{TABLE}_{name}")


def _replace_checks(conditions: dict[str, str], *, not_valid_then_validate: bool) -> None:
    for name in conditions:
        op.drop_constraint(_name(name), TABLE, type_="check")
    for name, condition in conditions.items():
        if not_valid_then_validate:
            op.execute(sa.text(f'ALTER TABLE {TABLE} ADD CONSTRAINT "{_name(name)}" '
                               f'CHECK ({condition}) NOT VALID'))
            op.execute(sa.text(f'ALTER TABLE {TABLE} VALIDATE CONSTRAINT "{_name(name)}"'))
        else:
            op.create_check_constraint(_name(name), TABLE, condition)


def upgrade() -> None:
    """Widen the rule CHECKs to the supported-rule registry (no data change)."""
    _replace_checks({name: new for name, new, _ in CHECKS}, not_valid_then_validate=True)


def downgrade() -> None:
    """Restore the Nepal-only CHECKs; refuses while India rows exist."""
    op.execute(sa.text(DOWNGRADE_GUARD))
    _replace_checks({name: old for name, _, old in CHECKS}, not_valid_then_validate=False)
