"""Case workbook upload and the single-profile role (owner request 2026-11-11, sections E2-E4).

* ``app_role``: new role ``ipdr_user`` (one profile with every IPDR permission; roles are defined later by the main
  application, which maps its own roles onto the IPDR permissions).
* ``ingest_batches.data_kind``: new kind ``case_workbook`` (one Excel workbook with several sheets, loaded as one
  custody batch; ``app.ingest.workbook``).
* New evidence tables, append-only like the SEC-02 tables (UPDATE rejected by trigger; the app role gets SELECT and
  INSERT only, no DELETE):

  - ``subscriber_profile``: subscriber details from the operator's customer records (name, address, ID document,
    contact), keyed by MSISDN / IMSI / IMEI; masked by default in every API response;
  - ``cell_site``: serving-cell reference (cell ID → site name, latitude/longitude, azimuth, coverage radius, city,
    state). Locations derived from it are the serving cell's area, never a handset GPS position;
  - ``device_artefact``: records recovered from a seized handset (e.g. browser history with .onion addresses) that
    an ISP cannot see; kept apart from the operator records and labelled as device forensics.

Revision ID: 0019_case_workbook
Revises: 0018_parser_xml
Create Date: 2026-11-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import UUID

revision = "0019_case_workbook"
down_revision = "0018_parser_xml"
branch_labels = None
depends_on = None

OLD_ROLES = ("viewer", "analyst", "investigator", "supervisor", "admin", "auditor")
NEW_ROLES = OLD_ROLES + ("ipdr_user",)
OLD_KINDS = ("ipdr_csv", "cgnat_log", "radius_acct", "cdr_csv", "netflow_v5", "netflow_v9", "ipfix", "sflow", "custom",
             "pgw_cdr")
NEW_KINDS = OLD_KINDS + ("case_workbook",)
MSISDN_E164 = r"^[1-9][0-9]{7,14}$"
IMSI_RE = r"^[0-9]{14,15}$"
IMEI_RE = r"^[0-9]{14,16}$"
APPEND_ONLY_MSG = "evidence is append-only; insert a correcting row that sets supersedes"
TABLES = ("subscriber_profile", "cell_site", "device_artefact")


def _app_role() -> str:
    return context.config.attributes["ipdr_app_role"]


def _provenance(table: str) -> list:
    return [
        sa.Column("ingest_batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_record_ref", sa.String(200), nullable=False),
        sa.Column("supersedes", UUID(as_uuid=True)),
        sa.Column("ingest_time", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["ingest_batch_id"], ["ingest_batches.id"], name=op.f(f"fk_{table}_ingest_batch_id")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f(f"fk_{table}_operator_id")),
        sa.ForeignKeyConstraint(["supersedes"], [f"{table}.id"], name=op.f(f"fk_{table}_supersedes")),
    ]


def _identity(table: str, msisdn: str = "msisdn") -> list:
    return [
        sa.CheckConstraint(f"{msisdn} IS NULL OR {msisdn} ~ '{MSISDN_E164}'", name=op.f(f"ck_{table}_{msisdn}_e164")),
        sa.CheckConstraint(f"imsi IS NULL OR imsi ~ '{IMSI_RE}'", name=op.f(f"ck_{table}_imsi_format")),
        sa.CheckConstraint(f"imei IS NULL OR imei ~ '{IMEI_RE}'", name=op.f(f"ck_{table}_imei_format")),
    ]


def _id_col() -> sa.Column:
    return sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid())


def upgrade() -> None:
    op.drop_constraint(op.f("ck_app_role_code_known"), "app_role", type_="check")
    op.create_check_constraint(op.f("ck_app_role_code_known"), "app_role", "code IN " + str(NEW_ROLES))
    op.execute("INSERT INTO app_role (code, description) VALUES ('ipdr_user', 'IPDR officer: every IPDR feature in one "
               "profile (single dashboard); identities stay masked by default and every action is audited')")
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(NEW_KINDS))

    op.create_table(
        "subscriber_profile",
        _id_col(),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("msisdn", sa.String(16)),
        sa.Column("imsi", sa.String(15)),
        sa.Column("imei", sa.String(16)),
        sa.Column("full_name", sa.String(200), nullable=False),
        sa.Column("address", sa.String(500)),
        sa.Column("city", sa.String(100)),
        sa.Column("state", sa.String(100)),
        sa.Column("pincode", sa.String(10)),
        sa.Column("email", sa.String(254)),
        sa.Column("alt_msisdn", sa.String(16)),
        sa.Column("id_document", sa.String(120)),
        sa.Column("connection_type", sa.String(16)),
        sa.Column("activation_date", sa.Date),
        sa.Column("device_model", sa.String(100)),
        *_provenance("subscriber_profile"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_subscriber_profile")),
        *_identity("subscriber_profile"),
        sa.CheckConstraint(f"alt_msisdn IS NULL OR alt_msisdn ~ '{MSISDN_E164}'",
                           name=op.f("ck_subscriber_profile_alt_msisdn_e164")),
        sa.CheckConstraint("msisdn IS NOT NULL OR imsi IS NOT NULL", name=op.f("ck_subscriber_profile_has_identity")),
    )
    op.create_index("ix_subscriber_profile_msisdn", "subscriber_profile", ["msisdn"],
                    postgresql_where=sa.text("msisdn IS NOT NULL"))
    op.create_index("ix_subscriber_profile_imsi", "subscriber_profile", ["imsi"],
                    postgresql_where=sa.text("imsi IS NOT NULL"))
    op.create_index("ix_subscriber_profile_imei", "subscriber_profile", ["imei"],
                    postgresql_where=sa.text("imei IS NOT NULL"))
    op.create_index("ix_subscriber_profile_ingest_batch_id", "subscriber_profile", ["ingest_batch_id"])

    op.create_table(
        "cell_site",
        _id_col(),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("cell_id", sa.String(32), nullable=False),
        sa.Column("site_id", sa.String(64)),
        sa.Column("site_name", sa.String(200), nullable=False),
        sa.Column("latitude", sa.Double, nullable=False),
        sa.Column("longitude", sa.Double, nullable=False),
        sa.Column("azimuth", sa.SmallInteger),
        sa.Column("coverage_m", sa.Integer),
        sa.Column("city", sa.String(100)),
        sa.Column("state", sa.String(100)),
        sa.Column("address", sa.String(300)),
        sa.Column("rat", sa.String(16)),
        *_provenance("cell_site"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cell_site")),
        sa.CheckConstraint("latitude BETWEEN -90 AND 90", name=op.f("ck_cell_site_lat_range")),
        sa.CheckConstraint("longitude BETWEEN -180 AND 180", name=op.f("ck_cell_site_lon_range")),
        sa.CheckConstraint("azimuth IS NULL OR azimuth BETWEEN 0 AND 359", name=op.f("ck_cell_site_azimuth_range")),
        sa.CheckConstraint("coverage_m IS NULL OR coverage_m BETWEEN 1 AND 100000", name=op.f("ck_cell_site_coverage_range")),
    )
    op.create_index("ix_cell_site_lookup", "cell_site", ["operator_id", "cell_id", "ingest_time"])
    op.create_index("ix_cell_site_ingest_batch_id", "cell_site", ["ingest_batch_id"])

    op.create_table(
        "device_artefact",
        _id_col(),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("msisdn", sa.String(16)),
        sa.Column("imsi", sa.String(15)),
        sa.Column("imei", sa.String(16)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("artefact_type", sa.String(32), nullable=False),
        sa.Column("url", sa.String(2000)),
        sa.Column("host", sa.String(253)),
        sa.Column("title", sa.String(300)),
        sa.Column("source", sa.String(200), nullable=False),
        sa.Column("note", sa.String(500)),
        *_provenance("device_artefact"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_device_artefact")),
        *_identity("device_artefact"),
        sa.CheckConstraint("msisdn IS NOT NULL OR imsi IS NOT NULL OR imei IS NOT NULL",
                           name=op.f("ck_device_artefact_has_identity")),
        sa.CheckConstraint("artefact_type IN ('browser_history', 'app_log', 'other')",
                           name=op.f("ck_device_artefact_artefact_type")),
    )
    op.create_index("ix_device_artefact_imei", "device_artefact", ["imei", "observed_at"],
                    postgresql_where=sa.text("imei IS NOT NULL"))
    op.create_index("ix_device_artefact_msisdn", "device_artefact", ["msisdn", "observed_at"],
                    postgresql_where=sa.text("msisdn IS NOT NULL"))
    op.create_index("ix_device_artefact_ingest_batch_id", "device_artefact", ["ingest_batch_id"])

    for table in TABLES:
        op.execute(f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE ON {table} FOR EACH ROW "
                   f"EXECUTE FUNCTION ipdr_reject_modification('{APPEND_ONLY_MSG}')")
        op.execute(f'GRANT SELECT, INSERT ON TABLE {table} TO "{_app_role()}"')


def downgrade() -> None:
    for table in reversed(TABLES):
        op.drop_table(table)
    op.drop_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_data_kind"), "ingest_batches", "data_kind IN " + str(OLD_KINDS))
    op.execute("DELETE FROM app_role WHERE code = 'ipdr_user'")      # fails while users hold the role (FK RESTRICT)
    op.drop_constraint(op.f("ck_app_role_code_known"), "app_role", type_="check")
    op.create_check_constraint(op.f("ck_app_role_code_known"), "app_role", "code IN " + str(OLD_ROLES))
