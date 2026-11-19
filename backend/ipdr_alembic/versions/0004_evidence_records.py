"""Evidence records: partitioned IPDR flows, NAT translations, AAA sessions, CDRs (SEC-02).

Revision ID: 0004_evidence_records
Revises: 0003_intake_custody
Create Date: 2026-11-07
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op
from sqlalchemy.dialects.postgresql import INET, INT4RANGE, TSTZRANGE, UUID

revision = "0004_evidence_records"
down_revision = "0003_intake_custody"
branch_labels = None
depends_on = None

MSISDN_E164 = r"^\+[1-9][0-9]{7,14}$"
IMSI_RE = r"^[0-9]{14,15}$"
IMEI_RE = r"^[0-9]{15}$"
IMEISV_RE = r"^[0-9]{16}$"
APPEND_ONLY_MSG = "evidence is append-only; insert a correcting row that sets supersedes"


def _in_schema(sql_text: str) -> str:
    """These functions name their schema (a pinned search_path, public.%I). When the IPDR tables are in a schema of a
    shared database (the single-database deployment: schema ipdr) and not in public, name that schema instead.
    current_schema() is the first schema of the owner login's search_path, where this migration creates its tables."""
    if op.get_context().as_sql:  # offline SQL generation has no connection to ask
        return sql_text
    schema = op.get_bind().exec_driver_sql("SELECT current_schema()").scalar()
    if schema == "public":
        return sql_text
    return sql_text.replace("search_path = public, pg_temp", f"search_path = {schema}, public, pg_temp").replace("public.", f"{schema}.")


def _grant(privileges: str, table: str) -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.execute(f'GRANT {privileges} ON TABLE {table} TO "{role}"')


def _append_only(table: str) -> None:
    op.execute(
        f"CREATE TRIGGER trg_{table}_append_only BEFORE UPDATE ON {table} FOR EACH ROW "
        f"EXECUTE FUNCTION ipdr_reject_modification('{APPEND_ONLY_MSG}')"
    )


def _port(table: str, column: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(f"{column} IS NULL OR {column} BETWEEN 0 AND 65535", name=op.f(f"ck_{table}_{column}_range"))


def _identity(table: str) -> list[sa.CheckConstraint]:
    return [
        sa.CheckConstraint(f"msisdn IS NULL OR msisdn ~ '{MSISDN_E164}'", name=op.f(f"ck_{table}_msisdn_e164")),
        sa.CheckConstraint(f"imsi IS NULL OR imsi ~ '{IMSI_RE}'", name=op.f(f"ck_{table}_imsi_format")),
        sa.CheckConstraint(f"imei IS NULL OR imei ~ '{IMEI_RE}'", name=op.f(f"ck_{table}_imei_format")),
        sa.CheckConstraint(f"imeisv IS NULL OR imeisv ~ '{IMEISV_RE}'", name=op.f(f"ck_{table}_imeisv_format")),
    ]


def _provenance(table: str, self_fk: bool) -> list:
    items = [
        sa.Column("ingest_batch_id", UUID(as_uuid=True), nullable=False),
        sa.Column("source_record_ref", sa.String(200), nullable=False),
        sa.Column("supersedes", UUID(as_uuid=True)),
        sa.Column("ingest_time", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.ForeignKeyConstraint(["ingest_batch_id"], ["ingest_batches.id"], name=op.f(f"fk_{table}_ingest_batch_id")),
        sa.ForeignKeyConstraint(["operator_id"], ["operators.id"], name=op.f(f"fk_{table}_operator_id")),
    ]
    if self_fk:
        items.append(sa.ForeignKeyConstraint(["supersedes"], [f"{table}.id"], name=op.f(f"fk_{table}_supersedes")))
    return items


def upgrade() -> None:
    # ---------------------------------------------------------------- ipdr_flow (partitioned by UTC day)
    t = "ipdr_flow"
    op.create_table(
        t,
        sa.Column("event_id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("source_type", sa.String(8), nullable=False),
        sa.Column("session_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("session_end", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "duration_ms", sa.BigInteger,
            sa.Computed("(EXTRACT(EPOCH FROM (session_end - session_start)) * 1000)::bigint", persisted=True),
        ),
        sa.Column("subscriber_ip", INET, nullable=False),
        sa.Column("subscriber_port", sa.Integer),
        sa.Column("nat_public_ip", INET),
        sa.Column("nat_public_port", sa.Integer),
        sa.Column("dst_ip", INET, nullable=False),
        sa.Column("dst_port", sa.Integer),
        sa.Column("dst_domain", sa.String(253)),
        sa.Column("domain_source", sa.String(8)),
        sa.Column("protocol", sa.SmallInteger, nullable=False),
        sa.Column("app_protocol", sa.String(32)),
        sa.Column("bytes_up", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("bytes_down", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("packets_up", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("packets_down", sa.BigInteger, nullable=False, server_default=sa.text("0")),
        sa.Column("sampling_rate", sa.Integer, nullable=False, server_default=sa.text("1")),
        sa.Column("msisdn", sa.String(16)),
        sa.Column("imsi", sa.String(15)),
        sa.Column("imei", sa.String(15)),
        sa.Column("imeisv", sa.String(16)),
        sa.Column("attribution", sa.String(8), nullable=False, server_default=sa.text("'none'")),
        sa.Column("attribution_ref", UUID(as_uuid=True)),
        sa.Column("session_type", sa.String(32)),
        sa.Column("apn", sa.String(100)),
        sa.Column("rat_type", sa.String(16)),
        sa.Column("cell_id", sa.String(32)),
        sa.Column("geo_dst_country", sa.String(2)),
        sa.Column("geo_dst_region", sa.String(100)),
        sa.Column("geo_dst_city", sa.String(100)),
        sa.Column("geo_dst_lat", sa.Double),
        sa.Column("geo_dst_lon", sa.Double),
        sa.Column("dst_asn", sa.BigInteger),
        sa.Column("dst_as_org", sa.String(200)),
        sa.Column("geoip_version_id", sa.Integer),  # FK added in 0005 with geoip_version
        *_provenance(t, self_fk=False),
        sa.PrimaryKeyConstraint("event_id", "session_start", name=op.f("pk_ipdr_flow")),
        sa.CheckConstraint("source_type IN ('ipfix', 'nfv9', 'nfv5', 'sflow', 'prop')", name=op.f("ck_ipdr_flow_source_type")),
        sa.CheckConstraint("session_end >= session_start", name=op.f("ck_ipdr_flow_session_order")),
        _port(t, "subscriber_port"),
        _port(t, "nat_public_port"),
        _port(t, "dst_port"),
        sa.CheckConstraint("protocol BETWEEN 0 AND 255", name=op.f("ck_ipdr_flow_protocol_range")),
        sa.CheckConstraint(
            "bytes_up >= 0 AND bytes_down >= 0 AND packets_up >= 0 AND packets_down >= 0",
            name=op.f("ck_ipdr_flow_counters_nonneg"),
        ),
        sa.CheckConstraint("sampling_rate >= 1", name=op.f("ck_ipdr_flow_sampling_rate_pos")),
        sa.CheckConstraint(
            "domain_source IS NULL OR domain_source IN ('observed', 'sni', 'dns', 'inferred')",
            name=op.f("ck_ipdr_flow_domain_source"),
        ),
        sa.CheckConstraint("(dst_domain IS NULL) = (domain_source IS NULL)", name=op.f("ck_ipdr_flow_domain_has_source")),
        *_identity(t),
        sa.CheckConstraint("attribution IN ('native', 'aaa_join', 'none')", name=op.f("ck_ipdr_flow_attribution")),
        sa.CheckConstraint(
            "attribution <> 'aaa_join' OR attribution_ref IS NOT NULL", name=op.f("ck_ipdr_flow_aaa_join_has_ref")
        ),
        sa.CheckConstraint(
            "geo_dst_country IS NULL OR geo_dst_country ~ '^[A-Z]{2}$'", name=op.f("ck_ipdr_flow_geo_country_format")
        ),
        sa.CheckConstraint("geo_dst_lat IS NULL OR geo_dst_lat BETWEEN -90 AND 90", name=op.f("ck_ipdr_flow_geo_lat_range")),
        sa.CheckConstraint(
            "geo_dst_lon IS NULL OR geo_dst_lon BETWEEN -180 AND 180", name=op.f("ck_ipdr_flow_geo_lon_range")
        ),
        sa.CheckConstraint("dst_asn IS NULL OR dst_asn BETWEEN 0 AND 4294967295", name=op.f("ck_ipdr_flow_dst_asn_range")),
        postgresql_partition_by="RANGE (session_start)",
    )
    op.create_index("ix_ipdr_flow_subscriber", t, ["operator_id", "subscriber_ip", "session_start"])
    op.create_index("ix_ipdr_flow_dst_ip", t, ["dst_ip", "session_start"])
    op.create_index(
        "ix_ipdr_flow_nat_public", t, ["nat_public_ip", "nat_public_port", "session_start"],
        postgresql_where=sa.text("nat_public_ip IS NOT NULL"),
    )
    for col in ("msisdn", "imsi", "imei"):
        op.create_index(f"ix_ipdr_flow_{col}", t, [col, "session_start"], postgresql_where=sa.text(f"{col} IS NOT NULL"))
    op.create_index("ix_ipdr_flow_ingest_batch_id", t, ["ingest_batch_id"])
    _append_only(t)
    op.execute("CREATE TABLE ipdr_flow_default PARTITION OF ipdr_flow DEFAULT")

    # Creates (idempotently) the partition for one UTC day. If rows for that day are already in the
    # DEFAULT partition they are moved into the new partition in the same transaction. SECURITY
    # DEFINER lets the app role call it without owning the table; search_path is pinned.
    op.execute(_in_schema(
        """
        CREATE FUNCTION ipdr_ensure_flow_partition(p_day date) RETURNS text
        LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
        DECLARE
            part_name text;
            lo timestamptz;
            hi timestamptz;
            cols text;
        BEGIN
            IF p_day IS NULL THEN
                RAISE EXCEPTION 'p_day must not be null' USING ERRCODE = 'null_value_not_allowed';
            END IF;
            part_name := 'ipdr_flow_p' || to_char(p_day, 'YYYYMMDD');
            lo := p_day::timestamp AT TIME ZONE 'UTC';
            hi := (p_day + 1)::timestamp AT TIME ZONE 'UTC';

            PERFORM pg_advisory_xact_lock(hashtext('ipdr_flow_partition'));
            IF to_regclass('public.' || part_name) IS NOT NULL THEN
                RETURN part_name;
            END IF;

            IF NOT EXISTS (SELECT 1 FROM ipdr_flow_default WHERE session_start >= lo AND session_start < hi) THEN
                EXECUTE format('CREATE TABLE public.%I PARTITION OF public.ipdr_flow FOR VALUES FROM (%L) TO (%L)',
                               part_name, lo, hi);
                RETURN part_name;
            END IF;

            -- Slow path: move that day's rows out of DEFAULT, then attach the filled table.
            SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum) INTO cols
            FROM pg_attribute
            WHERE attrelid = 'public.ipdr_flow'::regclass AND attnum > 0 AND NOT attisdropped AND attgenerated = '';

            EXECUTE format('CREATE TABLE public.%I (LIKE public.ipdr_flow INCLUDING ALL)', part_name);

            -- PostgreSQL checks an FK that references a partitioned table against the physical
            -- partition, so rows referenced from ti_match cannot leave DEFAULT while referenced.
            -- Park those matches, move the flows, attach, then restore the matches unchanged
            -- (same id, matched_at, mode). Any future table referencing ipdr_flow must be
            -- handled here in the same way. (ti_match exists from revision 0005 onwards.)
            IF to_regclass('public.ti_match') IS NOT NULL THEN
                CREATE TEMP TABLE ipdr_parked_ti_match ON COMMIT DROP AS
                    SELECT * FROM public.ti_match WHERE session_start >= lo AND session_start < hi;
                DELETE FROM public.ti_match m USING ipdr_parked_ti_match p WHERE m.id = p.id;
            END IF;

            EXECUTE format(
                'WITH moved AS (DELETE FROM public.ipdr_flow_default WHERE session_start >= %L AND session_start < %L '
                'RETURNING %s) INSERT INTO public.%I (%s) SELECT %s FROM moved',
                lo, hi, cols, part_name, cols, cols);
            EXECUTE format('ALTER TABLE public.ipdr_flow ATTACH PARTITION public.%I FOR VALUES FROM (%L) TO (%L)',
                           part_name, lo, hi);

            IF to_regclass('public.ti_match') IS NOT NULL THEN
                INSERT INTO public.ti_match SELECT * FROM ipdr_parked_ti_match;
                DROP TABLE ipdr_parked_ti_match;
            END IF;
            RETURN part_name;
        END
        $$
        """
    ))
    role = context.config.attributes["ipdr_app_role"]
    op.execute("REVOKE ALL ON FUNCTION ipdr_ensure_flow_partition(date) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION ipdr_ensure_flow_partition(date) TO "{role}"')

    # ---------------------------------------------------------------- nat_translation
    t = "nat_translation"
    op.create_table(
        t,
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("nat_device", sa.String(100), nullable=False),
        sa.Column("realm", sa.String(100)),
        sa.Column("private_ip", INET, nullable=False),
        sa.Column("private_port", sa.Integer),
        sa.Column("public_ip", INET, nullable=False),
        sa.Column("port_start", sa.Integer, nullable=False),
        sa.Column("port_end", sa.Integer, nullable=False),
        sa.Column("protocol", sa.SmallInteger),
        sa.Column("alloc_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("alloc_end", sa.DateTime(timezone=True)),
        sa.Column("event_kind", sa.String(8), nullable=False),
        sa.Column("port_range", INT4RANGE, sa.Computed("CASE WHEN port_start <= port_end THEN int4range(port_start, port_end, '[]'::text) END", persisted=True)),
        sa.Column(
            "alloc_period", TSTZRANGE, sa.Computed("CASE WHEN alloc_end IS NULL OR alloc_end >= alloc_start THEN tstzrange(alloc_start, alloc_end, '[]'::text) END", persisted=True)
        ),
        *_provenance(t, self_fk=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_nat_translation")),
        sa.CheckConstraint(
            "port_start BETWEEN 0 AND 65535 AND port_end BETWEEN 0 AND 65535", name=op.f("ck_nat_translation_port_range")
        ),
        sa.CheckConstraint("port_start <= port_end", name=op.f("ck_nat_translation_port_order")),
        _port(t, "private_port"),
        sa.CheckConstraint("protocol IS NULL OR protocol BETWEEN 0 AND 255", name=op.f("ck_nat_translation_protocol_range")),
        sa.CheckConstraint("alloc_end IS NULL OR alloc_end >= alloc_start", name=op.f("ck_nat_translation_alloc_order")),
        sa.CheckConstraint("event_kind IN ('session', 'pba')", name=op.f("ck_nat_translation_event_kind")),
        sa.CheckConstraint(
            "event_kind <> 'session' OR port_start = port_end", name=op.f("ck_nat_translation_session_single_port")
        ),
    )
    op.create_index(
        "ix_nat_translation_lookup", t, ["public_ip", "port_range", "alloc_period"],
        postgresql_using="gist", postgresql_ops={"public_ip": "gist_inet_ops"},
    )
    op.create_index("ix_nat_translation_private", t, ["private_ip", "alloc_start"])
    op.create_index("ix_nat_translation_ingest_batch_id", t, ["ingest_batch_id"])
    _append_only(t)

    # ---------------------------------------------------------------- aaa_session
    t = "aaa_session"
    op.create_table(
        t,
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("realm", sa.String(100)),
        sa.Column("framed_ip", INET, nullable=False),
        sa.Column("msisdn", sa.String(16)),
        sa.Column("imsi", sa.String(15)),
        sa.Column("imei", sa.String(15)),
        sa.Column("imeisv", sa.String(16)),
        sa.Column("session_id", sa.String(128), nullable=False),
        sa.Column("nas_ip", INET),
        sa.Column("acct_start", sa.DateTime(timezone=True), nullable=False),
        sa.Column("acct_stop", sa.DateTime(timezone=True)),
        sa.Column("last_interim", sa.DateTime(timezone=True)),
        sa.Column("rat_type", sa.String(16)),
        sa.Column("cell_id", sa.String(64)),
        sa.Column(
            "session_period", TSTZRANGE, sa.Computed("CASE WHEN acct_stop IS NULL OR acct_stop >= acct_start THEN tstzrange(acct_start, acct_stop, '[]'::text) END", persisted=True)
        ),
        *_provenance(t, self_fk=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_aaa_session")),
        *_identity(t),
        sa.CheckConstraint("msisdn IS NOT NULL OR imsi IS NOT NULL", name=op.f("ck_aaa_session_has_identity")),
        sa.CheckConstraint("acct_stop IS NULL OR acct_stop >= acct_start", name=op.f("ck_aaa_session_acct_order")),
        sa.CheckConstraint(
            "last_interim IS NULL OR last_interim >= acct_start", name=op.f("ck_aaa_session_interim_after_start")
        ),
    )
    op.create_index(
        "ix_aaa_session_lookup", t, ["framed_ip", "session_period"],
        postgresql_using="gist", postgresql_ops={"framed_ip": "gist_inet_ops"},
    )
    for col in ("msisdn", "imsi"):
        op.create_index(f"ix_aaa_session_{col}", t, [col, "acct_start"], postgresql_where=sa.text(f"{col} IS NOT NULL"))
    op.create_index("ix_aaa_session_ingest_batch_id", t, ["ingest_batch_id"])
    _append_only(t)

    # ---------------------------------------------------------------- cdr_record
    t = "cdr_record"
    op.create_table(
        t,
        sa.Column("id", UUID(as_uuid=True), nullable=False, server_default=sa.func.gen_random_uuid()),
        sa.Column("operator_id", sa.SmallInteger, nullable=False),
        sa.Column("record_type", sa.String(8), nullable=False),
        sa.Column("direction", sa.String(4)),
        sa.Column("a_msisdn", sa.String(16), nullable=False),
        sa.Column("b_number", sa.String(21)),
        sa.Column("imsi", sa.String(15)),
        sa.Column("imei", sa.String(15)),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("duration_s", sa.Integer, nullable=False, server_default=sa.text("0")),
        sa.Column("cell_id", sa.String(32)),
        sa.Column("lac", sa.String(16)),
        *_provenance(t, self_fk=True),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_cdr_record")),
        sa.CheckConstraint("record_type IN ('voice', 'sms', 'data')", name=op.f("ck_cdr_record_record_type")),
        sa.CheckConstraint("direction IS NULL OR direction IN ('mo', 'mt')", name=op.f("ck_cdr_record_direction")),
        sa.CheckConstraint("record_type = 'data' OR direction IS NOT NULL", name=op.f("ck_cdr_record_voice_sms_direction")),
        sa.CheckConstraint("record_type = 'data' OR b_number IS NOT NULL", name=op.f("ck_cdr_record_voice_sms_b_number")),
        sa.CheckConstraint(f"a_msisdn ~ '{MSISDN_E164}'", name=op.f("ck_cdr_record_a_msisdn_e164")),
        sa.CheckConstraint(r"b_number IS NULL OR b_number ~ '^\+?[0-9]{2,20}$'", name=op.f("ck_cdr_record_b_number_format")),
        sa.CheckConstraint(f"imsi IS NULL OR imsi ~ '{IMSI_RE}'", name=op.f("ck_cdr_record_imsi_format")),
        sa.CheckConstraint(f"imei IS NULL OR imei ~ '{IMEI_RE}'", name=op.f("ck_cdr_record_imei_format")),
        sa.CheckConstraint("duration_s >= 0", name=op.f("ck_cdr_record_duration_nonneg")),
    )
    op.create_index("ix_cdr_record_a_msisdn", t, ["a_msisdn", "start_time"])
    for col in ("b_number", "imsi", "imei"):
        op.create_index(f"ix_cdr_record_{col}", t, [col, "start_time"], postgresql_where=sa.text(f"{col} IS NOT NULL"))
    op.create_index("ix_cdr_record_ingest_batch_id", t, ["ingest_batch_id"])
    _append_only(t)

    for table in ("ipdr_flow", "nat_translation", "aaa_session", "cdr_record"):
        _grant("SELECT, INSERT", table)


def downgrade() -> None:
    op.drop_table("cdr_record")
    op.drop_table("aaa_session")
    op.drop_table("nat_translation")
    op.execute("DROP FUNCTION ipdr_ensure_flow_partition(date)")
    op.drop_table("ipdr_flow")  # drops every partition with it
