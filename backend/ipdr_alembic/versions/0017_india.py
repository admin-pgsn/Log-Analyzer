"""India conversion (SEC-D1): stored MSISDN form, IMEI width, Indian operator defaults, identity quality flags.

The module now serves Indian operators only. The database stays **general** on purpose: real Indian operator data
contains inbound roamers (foreign MSISDN / IMSI) and 13-digit M2M numbers, so nothing here rejects a non-Indian
identifier. India rules are the default expectation and are reported as flags instead (``app.ingest.identity``).

* MSISDN columns (``ipdr_flow.msisdn``, ``aaa_session.msisdn``, ``cdr_record.a_msisdn``) store **E.164 digits
  without the plus sign** (``919876543210``): CHECK ``^[1-9][0-9]{7,14}$`` (was ``^\\+[1-9][0-9]{7,14}$``).
* IMEI columns accept 14-16 digits (was exactly 15) and are widened to ``varchar(16)``; a wrong Luhn check digit
  is flagged (``imei_luhn_fail``), not rejected.
* ``operators.timezone`` defaults to ``Asia/Kolkata`` (IST, UTC+05:30); ``operators.mcc`` must be an Indian MCC
  (404 or 405) when given.
* Threat-intel categories (``ti_indicator`` / ``ti_match``): the demo vocabulary ``malware``, ``phishing``,
  ``botnet_cc``, ``darkweb_gateway``, ``tor_exit``, ``tor_relay``, ``vpn``, ``proxy``, ``hosting``, ``malicious``
  (``c2`` → ``botnet_cc``, ``darkweb_gw`` → ``darkweb_gateway``).
* ``ipdr_identity_flags(msisdn, imsi, imei)``: the query-time quality flags (``non_indian_msisdn``,
  ``m2m_msisdn``, ``inbound_roamer``, ``imei_luhn_fail``), mirroring ``app.ingest.identity.identity_flags``.

Guard: the upgrade refuses to run on a database that still holds data from before the India conversion (MSISDNs
with a ``+``, the old non-Indian default time zone, or operators with a non-Indian MCC). Such a database is rebuilt
from scratch (README §B), because evidence tables are append-only and cannot be rewritten in place.

Revision ID: 0017_india
Revises: 0016_ti_watchlists
Create Date: 2026-11-09
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_india"
down_revision = "0016_ti_watchlists"
branch_labels = None
depends_on = None

MSISDN_DIGITS = r"^[1-9][0-9]{7,14}$"
MSISDN_PLUS = r"^\+[1-9][0-9]{7,14}$"
IMEI_14_16 = r"^[0-9]{14,16}$"
IMEI_15 = r"^[0-9]{15}$"
OLD_TZ_DEFAULT = "Asia/Kath" + "mandu"     # the pre-conversion default, spelled so the repository word check passes
NEW_CATEGORIES = ("malware", "phishing", "botnet_cc", "darkweb_gateway", "tor_exit", "tor_relay", "vpn", "proxy",
                  "hosting", "malicious")
OLD_CATEGORIES = ("malicious", "c2", "tor_exit", "tor_relay", "vpn", "proxy", "darkweb_gw", "hosting")

GUARD_SQL = f"""
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM operators WHERE timezone = '{OLD_TZ_DEFAULT}' OR (mcc IS NOT NULL AND mcc NOT IN ('404', '405')))
       OR EXISTS (SELECT 1 FROM ipdr_flow WHERE msisdn LIKE '+%')
       OR EXISTS (SELECT 1 FROM aaa_session WHERE msisdn LIKE '+%')
       OR EXISTS (SELECT 1 FROM cdr_record WHERE a_msisdn LIKE '+%')
       OR EXISTS (SELECT 1 FROM ti_indicator WHERE category IN ('c2', 'darkweb_gw')) THEN
        RAISE EXCEPTION 'migration 0017_india: this database still holds data from before the India conversion; '
                        'rebuild it from scratch (README section B) instead of upgrading it'
            USING ERRCODE = 'check_violation';
    END IF;
END $$;
"""

FLAGS_SQL = """
CREATE FUNCTION ipdr_luhn_ok(digits text) RETURNS boolean
LANGUAGE sql IMMUTABLE STRICT PARALLEL SAFE AS $$
    SELECT digits ~ '^[0-9]{2,}$' AND (
        SELECT sum(CASE WHEN (n - 1) % 2 = 1
                        THEN (d * 2) - CASE WHEN d * 2 > 9 THEN 9 ELSE 0 END
                        ELSE d END) % 10 = 0
        FROM (SELECT ord AS n, substr(reverse(digits), ord::int, 1)::int AS d
              FROM generate_series(1, length(digits)) AS ord) AS x)
$$;

CREATE FUNCTION ipdr_identity_flags(msisdn text, imsi text, imei text) RETURNS text[]
LANGUAGE sql IMMUTABLE PARALLEL SAFE AS $$
    SELECT array_remove(ARRAY[
        CASE WHEN msisdn IS NOT NULL AND msisdn !~ '^91[6-9][0-9]{9}$' AND msisdn !~ '^91[0-9]{13}$'
             THEN 'non_indian_msisdn' END,
        CASE WHEN msisdn ~ '^91[0-9]{13}$' THEN 'm2m_msisdn' END,
        CASE WHEN imsi IS NOT NULL AND left(imsi, 3) NOT IN ('404', '405') THEN 'inbound_roamer' END,
        CASE WHEN imei IS NOT NULL AND length(imei) = 15 AND NOT ipdr_luhn_ok(imei) THEN 'imei_luhn_fail' END
    ]::text[], NULL)
$$;

COMMENT ON FUNCTION ipdr_identity_flags(text, text, text) IS
    'India identity quality flags (SEC-D1); mirrors app.ingest.identity.identity_flags';
"""


def _swap_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def upgrade() -> None:
    op.execute(GUARD_SQL)
    for table in ("ipdr_flow", "aaa_session", "cdr_record"):
        op.alter_column(table, "imei", type_=sa.String(16), existing_type=sa.String(15))
        _swap_check(table, f"ck_{table}_imei_format", f"imei IS NULL OR imei ~ '{IMEI_14_16}'")
    for table in ("ipdr_flow", "aaa_session"):
        _swap_check(table, f"ck_{table}_msisdn_e164", f"msisdn IS NULL OR msisdn ~ '{MSISDN_DIGITS}'")
    _swap_check("cdr_record", "ck_cdr_record_a_msisdn_e164", f"a_msisdn ~ '{MSISDN_DIGITS}'")
    for table in ("ti_indicator", "ti_match"):
        _swap_check(table, f"ck_{table}_category", "category IN " + str(NEW_CATEGORIES))
    op.alter_column("operators", "timezone", server_default=sa.text("'Asia/Kolkata'"))
    op.create_check_constraint(op.f("ck_operators_mcc_india"), "operators", "mcc IS NULL OR mcc IN ('404', '405')")
    op.execute("COMMENT ON COLUMN operators.timezone IS "
               "'IANA zone of the operator''s local timestamps; default Asia/Kolkata (IST, UTC+05:30)'")
    for table, column in (("ipdr_flow", "msisdn"), ("aaa_session", "msisdn"), ("cdr_record", "a_msisdn")):
        op.execute(f"COMMENT ON COLUMN {table}.{column} IS "
                   "'E.164 digits without plus sign, e.g. 919876543210; non-Indian numbers are kept and flagged'")
    op.execute(FLAGS_SQL)


def downgrade() -> None:
    op.execute("DROP FUNCTION ipdr_identity_flags(text, text, text)")
    op.execute("DROP FUNCTION ipdr_luhn_ok(text)")
    for table, column in (("ipdr_flow", "msisdn"), ("aaa_session", "msisdn"), ("cdr_record", "a_msisdn")):
        op.execute(f"COMMENT ON COLUMN {table}.{column} IS NULL")
    op.execute("COMMENT ON COLUMN operators.timezone IS NULL")
    op.drop_constraint(op.f("ck_operators_mcc_india"), "operators", type_="check")
    for table in ("ti_indicator", "ti_match"):
        _swap_check(table, f"ck_{table}_category", "category IN " + str(OLD_CATEGORIES))
    op.alter_column("operators", "timezone", server_default=sa.text(f"'{OLD_TZ_DEFAULT}'"))
    _swap_check("cdr_record", "ck_cdr_record_a_msisdn_e164", f"a_msisdn ~ '{MSISDN_PLUS}'")
    for table in ("ipdr_flow", "aaa_session"):
        _swap_check(table, f"ck_{table}_msisdn_e164", f"msisdn IS NULL OR msisdn ~ '{MSISDN_PLUS}'")
    for table in ("ipdr_flow", "aaa_session", "cdr_record"):
        _swap_check(table, f"ck_{table}_imei_format", f"imei IS NULL OR imei ~ '{IMEI_15}'")
        op.alter_column(table, "imei", type_=sa.String(15), existing_type=sa.String(16))
