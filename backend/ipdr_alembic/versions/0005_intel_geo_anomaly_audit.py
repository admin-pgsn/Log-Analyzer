"""GeoIP versions/ranges, threat-intel snapshots/indicators/matches, anomalies, audit ledger (SEC-02).

Revision ID: 0005_intel_geo_anomaly_audit
Revises: 0004_evidence_records
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import CIDR, INET, JSONB, UUID

revision = "0005_intel_geo_anomaly_audit"
down_revision = "0004_evidence_records"
branch_labels = None
depends_on = None

SHA256_RE = r"^[0-9a-f]{64}$"
TI_CATEGORIES = ("malicious", "c2", "tor_exit", "tor_relay", "vpn", "proxy", "darkweb_gw", "hosting")
ANOMALY_DETECTORS = (
    "volume_spike", "exfil_ratio", "fan_out", "new_country", "new_asn", "night_shift", "beaconing", "tor_vpn_onset",
)
ANOMALY_STATUSES = ("new", "acknowledged", "dismissed", "escalated")


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def upgrade() -> None:
    # ---------------------------------------------------------------- GeoIP
    op.create_table(
        "geoip_version",
        sa.Column("id", sa.Integer, sa.Identity(always=False), nullable=False),
        sa.Column("source", sa.String(64), nullable=False),
        sa.Column("version_label", sa.String(64), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("record_count", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.text("false")),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_geoip_version")),
        sa.UniqueConstraint("source", "version_label", name=op.f("uq_geoip_version_source_version_label")),
        sa.CheckConstraint(f"sha256 ~ '{SHA256_RE}'", name=op.f("ck_geoip_version_sha256_format")),
        sa.CheckConstraint("record_count >= 0", name=op.f("ck_geoip_version_record_count_nonneg")),
    )
    op.create_index(
        "uq_geoip_version_one_active", "geoip_version", ["source"], unique=True, postgresql_where=sa.text("is_active")
    )
    op.create_foreign_key(
        "fk_ipdr_flow_geoip_version_id", "ipdr_flow", "geoip_version", ["geoip_version_id"], ["id"]
    )

    op.create_table(
        "geoip_range",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("version_id", sa.Integer, nullable=False),
        sa.Column("network", CIDR, nullable=False),
        sa.Column("country_code", sa.String(2)),
        sa.Column("region", sa.String(100)),
        sa.Column("city", sa.String(100)),
        sa.Column("latitude", sa.Double),
        sa.Column("longitude", sa.Double),
        sa.Column("asn", sa.BigInteger),
        sa.Column("as_org", sa.String(200)),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_geoip_range")),
        sa.ForeignKeyConstraint(["version_id"], ["geoip_version.id"], name=op.f("fk_geoip_range_version_id")),
        sa.CheckConstraint(
            "country_code IS NULL OR country_code ~ '^[A-Z]{2}$'", name=op.f("ck_geoip_range_country_format")
        ),
        sa.CheckConstraint("latitude IS NULL OR latitude BETWEEN -90 AND 90", name=op.f("ck_geoip_range_lat_range")),
        sa.CheckConstraint("longitude IS NULL OR longitude BETWEEN -180 AND 180", name=op.f("ck_geoip_range_lon_range")),
        sa.CheckConstraint("asn IS NULL OR asn BETWEEN 0 AND 4294967295", name=op.f("ck_geoip_range_asn_range")),
    )
    op.create_index(
        "ix_geoip_range_lookup", "geoip_range", ["version_id", "network"],
        postgresql_using="gist", postgresql_ops={"network": "inet_ops"},
    )

    # ---------------------------------------------------------------- Threat intelligence
    op.create_table(
        "ti_feed_snapshot",
        sa.Column("id", sa.Integer, sa.Identity(always=False), nullable=False),
        sa.Column("feed", sa.String(64), nullable=False),
        sa.Column("version_label", sa.String(64), nullable=False),
        sa.Column("source_url", sa.Text),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("retrieved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("indicator_count", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("loaded_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ti_feed_snapshot")),
        sa.UniqueConstraint("feed", "version_label", name=op.f("uq_ti_feed_snapshot_feed_version_label")),
        sa.CheckConstraint(f"sha256 ~ '{SHA256_RE}'", name=op.f("ck_ti_feed_snapshot_sha256_format")),
        sa.CheckConstraint(r"feed ~ '^[a-z0-9_]{2,64}$'", name=op.f("ck_ti_feed_snapshot_feed_format")),
        sa.CheckConstraint("indicator_count >= 0", name=op.f("ck_ti_feed_snapshot_indicator_count_nonneg")),
    )

    op.create_table(
        "ti_indicator",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("snapshot_id", sa.Integer, nullable=False),
        sa.Column("indicator_type", sa.String(8), nullable=False),
        sa.Column("ip_network", CIDR),
        sa.Column("domain", sa.String(253)),
        sa.Column("url", sa.Text),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("confidence", sa.SmallInteger, nullable=False),
        sa.Column("score", sa.SmallInteger, nullable=False),
        sa.Column("first_seen", sa.DateTime(timezone=True)),
        sa.Column("valid_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("valid_to", sa.DateTime(timezone=True)),
        sa.Column("description", sa.Text),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ti_indicator")),
        sa.ForeignKeyConstraint(["snapshot_id"], ["ti_feed_snapshot.id"], name=op.f("fk_ti_indicator_snapshot_id")),
        sa.CheckConstraint("indicator_type IN ('ip', 'cidr', 'domain', 'url')", name=op.f("ck_ti_indicator_indicator_type")),
        sa.CheckConstraint(
            "(indicator_type IN ('ip', 'cidr') AND ip_network IS NOT NULL AND domain IS NULL AND url IS NULL)"
            " OR (indicator_type = 'domain' AND domain IS NOT NULL AND ip_network IS NULL AND url IS NULL)"
            " OR (indicator_type = 'url' AND url IS NOT NULL AND ip_network IS NULL)",
            name=op.f("ck_ti_indicator_value_matches_type"),
        ),
        sa.CheckConstraint(
            "indicator_type <> 'ip' OR masklen(ip_network) = CASE family(ip_network) WHEN 4 THEN 32 ELSE 128 END",
            name=op.f("ck_ti_indicator_ip_is_host"),
        ),
        sa.CheckConstraint("domain IS NULL OR domain = lower(domain)", name=op.f("ck_ti_indicator_domain_lowercase")),
        sa.CheckConstraint("category IN " + str(TI_CATEGORIES), name=op.f("ck_ti_indicator_category")),
        sa.CheckConstraint("confidence BETWEEN 0 AND 100", name=op.f("ck_ti_indicator_confidence_range")),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name=op.f("ck_ti_indicator_score_range")),
        sa.CheckConstraint("valid_to IS NULL OR valid_to >= valid_from", name=op.f("ck_ti_indicator_validity_order")),
    )
    op.create_index(
        "ix_ti_indicator_ip_network", "ti_indicator", ["ip_network"],
        postgresql_using="gist", postgresql_ops={"ip_network": "inet_ops"},
        postgresql_where=sa.text("ip_network IS NOT NULL"),
    )
    op.create_index(
        "ix_ti_indicator_domain", "ti_indicator", ["domain"], postgresql_where=sa.text("domain IS NOT NULL")
    )
    op.create_index("ix_ti_indicator_snapshot_id", "ti_indicator", ["snapshot_id"])

    op.create_table(
        "ti_match",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("event_id", UUID(as_uuid=True), nullable=False),
        sa.Column("session_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("indicator_id", sa.BigInteger, nullable=False),
        sa.Column("category", sa.String(16), nullable=False),
        sa.Column("matched_on", sa.String(16), nullable=False),
        sa.Column("match_mode", sa.String(8), nullable=False),
        sa.Column("matched_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_ti_match")),
        sa.ForeignKeyConstraint(
            ["event_id", "session_start"], ["ipdr_flow.event_id", "ipdr_flow.session_start"],
            name=op.f("fk_ti_match_flow"),
        ),
        sa.ForeignKeyConstraint(["indicator_id"], ["ti_indicator.id"], name=op.f("fk_ti_match_indicator_id")),
        sa.UniqueConstraint("event_id", "session_start", "indicator_id", name=op.f("uq_ti_match_event_indicator")),
        sa.CheckConstraint("category IN " + str(TI_CATEGORIES), name=op.f("ck_ti_match_category")),
        sa.CheckConstraint("matched_on IN ('dst_ip', 'dst_domain')", name=op.f("ck_ti_match_matched_on")),
        sa.CheckConstraint("match_mode IN ('realtime', 'retro')", name=op.f("ck_ti_match_match_mode")),
    )
    op.create_index("ix_ti_match_indicator_id", "ti_match", ["indicator_id"])
    op.create_index("ix_ti_match_matched_at", "ti_match", ["matched_at"])
    op.execute(
        "CREATE TRIGGER trg_ti_match_append_only BEFORE UPDATE ON ti_match FOR EACH ROW "
        "EXECUTE FUNCTION ipdr_reject_modification('matches are append-only')"
    )

    # ---------------------------------------------------------------- Anomalies
    op.create_table(
        "anomaly",
        sa.Column("id", sa.BigInteger, sa.Identity(always=False), nullable=False),
        sa.Column("detector", sa.String(32), nullable=False),
        sa.Column("model_version", sa.String(32), nullable=False),
        sa.Column("subject_type", sa.String(16), nullable=False),
        sa.Column("subject_value", sa.String(64), nullable=False),
        sa.Column("operator_id", sa.SmallInteger),
        sa.Column("window_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("window_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column("feature", sa.String(64), nullable=False),
        sa.Column("baseline_median", sa.Double),
        sa.Column("baseline_mad", sa.Double),
        sa.Column("observed", sa.Double, nullable=False),
        sa.Column("robust_z", sa.Double),
        sa.Column("score", sa.Double, nullable=False),
        sa.Column("explanation", sa.Text, nullable=False),
        sa.Column("status", sa.String(16), nullable=False, server_default=sa.text("'new'")),
        sa.Column("detected_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_anomaly")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f("fk_anomaly_operator_id")),
        sa.CheckConstraint("detector IN " + str(ANOMALY_DETECTORS), name=op.f("ck_anomaly_detector")),
        sa.CheckConstraint("subject_type IN ('msisdn', 'subscriber_ip', 'imsi')", name=op.f("ck_anomaly_subject_type")),
        sa.CheckConstraint("window_end > window_start", name=op.f("ck_anomaly_window_order")),
        sa.CheckConstraint("baseline_mad IS NULL OR baseline_mad >= 0", name=op.f("ck_anomaly_mad_nonneg")),
        sa.CheckConstraint("score BETWEEN 0 AND 100", name=op.f("ck_anomaly_score_range")),
        sa.CheckConstraint("length(explanation) > 0", name=op.f("ck_anomaly_explanation_present")),
        sa.CheckConstraint("status IN " + str(ANOMALY_STATUSES), name=op.f("ck_anomaly_status")),
    )
    op.create_index("ix_anomaly_subject", "anomaly", ["subject_type", "subject_value", "window_start"])
    op.create_index("ix_anomaly_status_detected_at", "anomaly", ["status", "detected_at"])

    # ---------------------------------------------------------------- Audit ledger (X-03)
    op.create_table(
        "audit_ledger",
        sa.Column("seq", sa.BigInteger, sa.Identity(always=True), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("actor_user_id", sa.BigInteger),
        sa.Column("actor_username", sa.String(64), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("target_type", sa.String(64)),
        sa.Column("target_ref", sa.String(256)),
        sa.Column("case_ref", sa.String(128)),
        sa.Column("justification", sa.Text),
        sa.Column("client_ip", INET),
        sa.Column("outcome", sa.String(16), nullable=False),
        sa.Column("details", JSONB, nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("prev_hash", sa.String(64), nullable=False),
        sa.Column("hash", sa.String(64), nullable=False),
        sa.PrimaryKeyConstraint("seq", name=op.f("pk_audit_ledger")),
        sa.ForeignKeyConstraint(["actor_user_id"], ["app_user.id"], name=op.f("fk_audit_ledger_actor_user_id")),
        sa.UniqueConstraint("prev_hash", name=op.f("uq_audit_ledger_prev_hash")),
        sa.UniqueConstraint("hash", name=op.f("uq_audit_ledger_hash")),
        sa.CheckConstraint(r"action ~ '^[a-z][a-z0-9_.]{0,63}$'", name=op.f("ck_audit_ledger_action_format")),
        sa.CheckConstraint("outcome IN ('success', 'denied', 'error')", name=op.f("ck_audit_ledger_outcome")),
        sa.CheckConstraint(f"prev_hash ~ '{SHA256_RE}'", name=op.f("ck_audit_ledger_prev_hash_format")),
        sa.CheckConstraint(f"hash ~ '{SHA256_RE}'", name=op.f("ck_audit_ledger_hash_format")),
        sa.CheckConstraint("hash <> prev_hash", name=op.f("ck_audit_ledger_hash_differs")),
        sa.CheckConstraint("jsonb_typeof(details) = 'object'", name=op.f("ck_audit_ledger_details_object")),
    )
    op.execute(
        "CREATE TRIGGER trg_audit_ledger_no_modify BEFORE UPDATE OR DELETE ON audit_ledger FOR EACH ROW "
        "EXECUTE FUNCTION ipdr_reject_modification('the audit ledger is append-only')"
    )
    op.execute(
        "CREATE TRIGGER trg_audit_ledger_no_truncate BEFORE TRUNCATE ON audit_ledger FOR EACH STATEMENT "
        "EXECUTE FUNCTION ipdr_reject_modification('the audit ledger is append-only')"
    )

    _grant("SELECT, INSERT, UPDATE", "geoip_version")
    _grant("SELECT, INSERT", "geoip_range")
    _grant("SELECT, INSERT", "ti_feed_snapshot")
    _grant("SELECT, INSERT, UPDATE", "ti_indicator")
    _grant("SELECT, INSERT", "ti_match")
    _grant("SELECT, INSERT, UPDATE", "anomaly")
    _grant("SELECT, INSERT", "audit_ledger")


def downgrade() -> None:
    op.drop_table("audit_ledger")
    op.drop_table("anomaly")
    op.drop_table("ti_match")
    op.drop_table("ti_indicator")
    op.drop_table("ti_feed_snapshot")
    op.drop_table("geoip_range")
    op.drop_constraint("fk_ipdr_flow_geoip_version_id", "ipdr_flow", type_="foreignkey")
    op.drop_table("geoip_version")
