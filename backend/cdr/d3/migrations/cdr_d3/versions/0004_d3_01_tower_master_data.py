"""D3-01: tower master data - import batches, row errors, tower versions, verification log.

Plan section 5.4. Owner decisions 2026-11-08:

* DR-09 APPROVED: no overlapping validity per logical tower, enforced by
  ``EXCLUDE USING gist (logical_key WITH =, validity WITH &&)``. ``btree_gist`` is a trusted
  extension; it is created by the migration role ``d3_owner`` (no superuser) in schema
  ``cdr_d3`` (``d3_owner`` has no CREATE on ``public``).
* DR-02 APPROVED: ``location`` is raw SQL ``geography(Point,4326)`` (PostGIS in ``public``);
  no GeoAlchemy2.

Immutability (all roles, including the owner):

* ``tower_import_batch``: no DELETE; identity columns write-once; status transitions only
  along the defined lifecycle; terminal batches frozen; ``completed_at`` set by the database.
* ``tower_import_error``, ``cell_tower_verification_log``: append-only.
* ``cell_tower_version``: no DELETE; every column write-once except ``valid_to`` (set once,
  from NULL) and the verification columns. Every verification change is written to
  ``cell_tower_verification_log`` by a SECURITY DEFINER trigger; ``verified_at`` is set by
  the database.
* No TRUNCATE on any of the four tables.
* INSERT rules (all roles, review correction 2026-11-08): batches start as
  ``awaiting_release`` with zero counts, no ``completed_at`` and no duplicate reference;
  tower versions start ``unverified`` with no verifier, verification time or note;
  ``created_at`` / ``recorded_at`` are always set by the database (``now()``).
* Integrity rules (owner approval 2026-11-08): a superseded version has the same
  ``logical_key`` (composite FK); a batch's file is a ``tower_source`` file (insert guard;
  file purpose and batch file are both immutable); a version's ``batch_id`` and
  ``source_file_id`` are both NULL or name a batch and exactly that batch's file (composite FK
  ``MATCH FULL``); a batch is never its own duplicate (CHECK); ``verified_at`` never changes
  without a logged verification change.

Least privilege for ``d3_app``: SELECT/INSERT on batches, errors and versions; column-limited
UPDATE; SELECT only on the verification log; no DELETE/TRUNCATE anywhere.

Revision ID: 0004_d3_01
Revises: 0003_phase0
Create Date: 2026-11-08
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0004_d3_01"
down_revision: str | Sequence[str] | None = "0003_phase0"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

APP_ROLE = "d3_app"

BATCH_TERMINAL = (
    "'validated_only', 'completed', 'partially_completed', 'failed', 'rejected_duplicate',"
    " 'rejected_content'"
)
BATCH_STATUSES = "'awaiting_release', 'validating', 'processing', " + BATCH_TERMINAL

CREATE_TABLES_SQL = f"""
CREATE TABLE cdr_d3.tower_import_batch (
    batch_id uuid NOT NULL,
    file_id uuid NOT NULL,
    source_type varchar(24) NOT NULL,
    source_reference varchar(255),
    operator_code varchar(16),
    identifier_format jsonb NOT NULL,
    effective_from timestamptz NOT NULL,
    status varchar(24) NOT NULL DEFAULT 'awaiting_release',
    duplicate_of_batch_id uuid,
    count_total integer NOT NULL DEFAULT 0,
    count_accepted integer NOT NULL DEFAULT 0,
    count_rejected integer NOT NULL DEFAULT 0,
    count_warnings integer NOT NULL DEFAULT 0,
    count_new_versions integer NOT NULL DEFAULT 0,
    count_closed_versions integer NOT NULL DEFAULT 0,
    count_unchanged integer NOT NULL DEFAULT 0,
    failure_reason varchar(64),
    requested_by varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    completed_at timestamptz,
    CONSTRAINT pk_tower_import_batch PRIMARY KEY (batch_id),
    CONSTRAINT fk_tower_import_batch_file_id_d3_file_object
        FOREIGN KEY (file_id) REFERENCES cdr_d3.d3_file_object (file_id),
    CONSTRAINT fk_tower_import_batch_duplicate_of_batch_id_tower_import_batch
        FOREIGN KEY (duplicate_of_batch_id) REFERENCES cdr_d3.tower_import_batch (batch_id),
    CONSTRAINT ck_tower_import_batch_source_type_valid
        CHECK (source_type IN ('operator_list', 'regulator', 'field_survey', 'manual')),
    CONSTRAINT ck_tower_import_batch_status_valid CHECK (status IN ({BATCH_STATUSES})),
    CONSTRAINT ck_tower_import_batch_identifier_format_object
        CHECK (jsonb_typeof(identifier_format) = 'object'),
    CONSTRAINT ck_tower_import_batch_counts_non_negative CHECK (
        count_total >= 0 AND count_accepted >= 0 AND count_rejected >= 0
        AND count_warnings >= 0 AND count_new_versions >= 0
        AND count_closed_versions >= 0 AND count_unchanged >= 0),
    CONSTRAINT ck_tower_import_batch_completed_when_terminal CHECK (
        (status IN ({BATCH_TERMINAL})) = (completed_at IS NOT NULL)),
    CONSTRAINT ck_tower_import_batch_duplicate_reference CHECK (
        status <> 'rejected_duplicate' OR duplicate_of_batch_id IS NOT NULL),
    CONSTRAINT ck_tower_import_batch_duplicate_not_self
        CHECK (duplicate_of_batch_id IS DISTINCT FROM batch_id),
    CONSTRAINT uq_tower_import_batch_batch_id_file_id UNIQUE (batch_id, file_id)
);
CREATE INDEX ix_tower_import_batch_file_id ON cdr_d3.tower_import_batch (file_id);

CREATE TABLE cdr_d3.tower_import_error (
    error_id bigint GENERATED ALWAYS AS IDENTITY,
    batch_id uuid NOT NULL,
    row_number integer NOT NULL,
    field_name varchar(64) NOT NULL,
    error_code varchar(48) NOT NULL,
    severity varchar(8) NOT NULL,
    message varchar(500) NOT NULL,
    raw_row jsonb,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_tower_import_error PRIMARY KEY (error_id),
    CONSTRAINT fk_tower_import_error_batch_id_tower_import_batch
        FOREIGN KEY (batch_id) REFERENCES cdr_d3.tower_import_batch (batch_id),
    CONSTRAINT ck_tower_import_error_severity_valid CHECK (severity IN ('error', 'warning')),
    CONSTRAINT ck_tower_import_error_row_number_positive CHECK (row_number >= 1)
);
CREATE INDEX ix_tower_import_error_batch_id_row_number
    ON cdr_d3.tower_import_error (batch_id, row_number);

CREATE TABLE cdr_d3.cell_tower_version (
    tower_version_id uuid NOT NULL,
    logical_key varchar(96) NOT NULL,
    network_generation varchar(2) NOT NULL,
    mcc char(3) NOT NULL,
    mnc varchar(3) NOT NULL,
    operator_code varchar(16),
    area_code_type varchar(3) NOT NULL,
    area_code integer,
    cell_id_kind varchar(8) NOT NULL,
    cell_identity bigint NOT NULL,
    site_id bigint,
    local_cell_id bigint,
    raw_identifier jsonb NOT NULL,
    latitude numeric(9, 6),
    longitude numeric(9, 6),
    location public.geography(Point, 4326),
    coordinates_status varchar(16) NOT NULL,
    address text,
    ward varchar(64),
    municipality varchar(128),
    district varchar(64),
    province varchar(64),
    area_label varchar(128),
    site_name varchar(128),
    azimuth_deg smallint,
    beamwidth_deg smallint,
    coverage_basis varchar(32),
    coverage_radius_m integer,
    coverage_source_reference varchar(255),
    coverage_verified_by varchar(64),
    coverage_verified_at timestamptz,
    source_type varchar(24) NOT NULL,
    source_reference varchar(255),
    batch_id uuid,
    source_row_number integer,
    source_file_id uuid,
    verification_status varchar(16) NOT NULL DEFAULT 'unverified',
    verified_by varchar(64),
    verified_at timestamptz,
    verification_note text,
    valid_from timestamptz NOT NULL,
    valid_to timestamptz,
    validity tstzrange GENERATED ALWAYS AS (tstzrange(valid_from, valid_to, '[)')) STORED,
    change_type varchar(16) NOT NULL,
    supersedes_version_id uuid,
    created_by varchar(64) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_cell_tower_version PRIMARY KEY (tower_version_id),
    CONSTRAINT uq_cell_tower_version_logical_key_valid_from UNIQUE (logical_key, valid_from),
    CONSTRAINT uq_cell_tower_version_tower_version_id_logical_key
        UNIQUE (tower_version_id, logical_key),
    -- batch_id and source_file_id: both NULL, or a batch and exactly that batch's file.
    CONSTRAINT fk_cell_tower_version_batch_id_tower_import_batch
        FOREIGN KEY (batch_id, source_file_id)
        REFERENCES cdr_d3.tower_import_batch (batch_id, file_id) MATCH FULL,
    CONSTRAINT fk_cell_tower_version_source_file_id_d3_file_object
        FOREIGN KEY (source_file_id) REFERENCES cdr_d3.d3_file_object (file_id),
    -- A superseded version belongs to the same logical tower.
    CONSTRAINT fk_cell_tower_version_supersedes_version_id_cell_tower_version
        FOREIGN KEY (supersedes_version_id, logical_key)
        REFERENCES cdr_d3.cell_tower_version (tower_version_id, logical_key),
    -- DR-09: no overlapping validity for one logical tower.
    CONSTRAINT xc_cell_tower_version_no_overlap
        EXCLUDE USING gist (logical_key WITH =, validity WITH &&),
    CONSTRAINT ck_cell_tower_version_generation_valid
        CHECK (network_generation IN ('2G', '3G', '4G', '5G')),
    CONSTRAINT ck_cell_tower_version_mcc_digits CHECK (mcc ~ '^[0-9]{{3}}$'),
    CONSTRAINT ck_cell_tower_version_mnc_digits CHECK (mnc ~ '^[0-9]{{2,3}}$'),
    CONSTRAINT ck_cell_tower_version_area_code_matches_generation CHECK (
        (network_generation IN ('2G', '3G') AND area_code_type = 'LAC'
            AND area_code IS NOT NULL AND area_code BETWEEN 0 AND 65535)
        OR (network_generation = '4G' AND area_code_type = 'TAC'
            AND (area_code IS NULL OR area_code BETWEEN 0 AND 65535))
        OR (network_generation = '5G' AND area_code_type = 'TAC'
            AND (area_code IS NULL OR area_code BETWEEN 0 AND 16777215))),
    CONSTRAINT ck_cell_tower_version_cell_kind_matches_generation CHECK (
        (network_generation = '2G' AND cell_id_kind = 'ci16')
        OR (network_generation = '3G' AND cell_id_kind IN ('cid16', 'ucid28'))
        OR (network_generation = '4G' AND cell_id_kind = 'eci28')
        OR (network_generation = '5G' AND cell_id_kind = 'nci36')),
    CONSTRAINT ck_cell_tower_version_cell_identity_range CHECK (
        cell_identity >= 0 AND cell_identity < CASE cell_id_kind
            WHEN 'ci16' THEN 65536 WHEN 'cid16' THEN 65536
            WHEN 'ucid28' THEN 268435456 WHEN 'eci28' THEN 268435456
            ELSE 68719476736 END),
    CONSTRAINT ck_cell_tower_version_logical_key_consistent CHECK (
        logical_key = network_generation || ':' || mcc || '-' || mnc || ':' || CASE cell_id_kind
            WHEN 'ci16' THEN 'LAC=' || area_code::text || ':' || 'CI=' || cell_identity::text
            WHEN 'cid16' THEN 'LAC=' || area_code::text || ':' || 'CID16=' || cell_identity::text
            WHEN 'ucid28' THEN 'LAC=' || area_code::text || ':' || 'UCID=' || cell_identity::text
            WHEN 'eci28' THEN 'ECI=' || cell_identity::text
            ELSE 'NCI=' || cell_identity::text END),
    CONSTRAINT ck_cell_tower_version_coordinates_pair
        CHECK ((latitude IS NULL) = (longitude IS NULL)),
    CONSTRAINT ck_cell_tower_version_latitude_range
        CHECK (latitude IS NULL OR latitude BETWEEN -90 AND 90),
    CONSTRAINT ck_cell_tower_version_longitude_range
        CHECK (longitude IS NULL OR longitude BETWEEN -180 AND 180),
    CONSTRAINT ck_cell_tower_version_location_matches_coordinates CHECK (
        (location IS NULL) = (latitude IS NULL)
        AND (location IS NULL OR (
            abs(public.ST_Y(location::public.geometry) - latitude::float8) < 0.0000005
            AND abs(public.ST_X(location::public.geometry) - longitude::float8) < 0.0000005))),
    CONSTRAINT ck_cell_tower_version_coordinates_status_valid CHECK (
        coordinates_status IN ('present', 'missing', 'disputed')
        AND (coordinates_status <> 'present' OR latitude IS NOT NULL)
        AND (coordinates_status <> 'missing' OR latitude IS NULL)),
    CONSTRAINT ck_cell_tower_version_azimuth_range
        CHECK (azimuth_deg IS NULL OR azimuth_deg BETWEEN 0 AND 359),
    CONSTRAINT ck_cell_tower_version_beamwidth_range
        CHECK (beamwidth_deg IS NULL OR beamwidth_deg BETWEEN 1 AND 360),
    CONSTRAINT ck_cell_tower_version_coverage_radius_positive
        CHECK (coverage_radius_m IS NULL OR coverage_radius_m > 0),
    CONSTRAINT ck_cell_tower_version_source_type_valid
        CHECK (source_type IN ('operator_list', 'regulator', 'field_survey', 'manual')),
    CONSTRAINT ck_cell_tower_version_verification_status_valid
        CHECK (verification_status IN ('unverified', 'verified', 'disputed', 'retired')),
    CONSTRAINT ck_cell_tower_version_verification_has_actor
        CHECK (verification_status = 'unverified' OR verified_by IS NOT NULL),
    CONSTRAINT ck_cell_tower_version_valid_to_after_valid_from
        CHECK (valid_to IS NULL OR valid_to > valid_from),
    CONSTRAINT ck_cell_tower_version_change_type_valid
        CHECK (change_type IN ('initial', 'update', 'retirement')),
    CONSTRAINT ck_cell_tower_version_supersedes_consistent
        CHECK ((change_type = 'initial') = (supersedes_version_id IS NULL)),
    CONSTRAINT ck_cell_tower_version_source_row_positive
        CHECK (source_row_number IS NULL OR source_row_number >= 1)
);
CREATE INDEX ix_cell_tower_version_location
    ON cdr_d3.cell_tower_version USING gist (location);
CREATE INDEX ix_cell_tower_version_mcc_mnc_network_generation_cell_identity
    ON cdr_d3.cell_tower_version (mcc, mnc, network_generation, cell_identity);
CREATE INDEX ix_cell_tower_version_operator_code_site_id
    ON cdr_d3.cell_tower_version (operator_code, site_id);
CREATE INDEX ix_cell_tower_version_district ON cdr_d3.cell_tower_version (district);
CREATE INDEX ix_cell_tower_version_verification_status
    ON cdr_d3.cell_tower_version (verification_status);
CREATE INDEX ix_cell_tower_version_batch_id ON cdr_d3.cell_tower_version (batch_id);

CREATE TABLE cdr_d3.cell_tower_verification_log (
    log_id bigint GENERATED ALWAYS AS IDENTITY,
    tower_version_id uuid NOT NULL,
    old_status varchar(16) NOT NULL,
    new_status varchar(16) NOT NULL,
    note text,
    actor varchar(64) NOT NULL,
    recorded_at timestamptz NOT NULL DEFAULT now(),
    CONSTRAINT pk_cell_tower_verification_log PRIMARY KEY (log_id),
    CONSTRAINT fk_cell_tower_verification_log_tower_version_id_cell_tower_version
        FOREIGN KEY (tower_version_id) REFERENCES cdr_d3.cell_tower_version (tower_version_id),
    CONSTRAINT ck_cell_tower_verification_log_status_valid CHECK (
        old_status IN ('unverified', 'verified', 'disputed', 'retired')
        AND new_status IN ('unverified', 'verified', 'disputed', 'retired'))
);
CREATE INDEX ix_cell_tower_verification_log_tower_version_id
    ON cdr_d3.cell_tower_verification_log (tower_version_id);
"""

# Only module constants are interpolated (no external input).
GUARDS_SQL = f"""
CREATE FUNCTION cdr_d3.tower_import_batch_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batches cannot be deleted (batch_id=%)',
            OLD.batch_id;
    END IF;
    IF NEW.batch_id IS DISTINCT FROM OLD.batch_id
       OR NEW.file_id IS DISTINCT FROM OLD.file_id
       OR NEW.source_type IS DISTINCT FROM OLD.source_type
       OR NEW.source_reference IS DISTINCT FROM OLD.source_reference
       OR NEW.operator_code IS DISTINCT FROM OLD.operator_code
       OR NEW.identifier_format IS DISTINCT FROM OLD.identifier_format
       OR NEW.effective_from IS DISTINCT FROM OLD.effective_from
       OR NEW.requested_by IS DISTINCT FROM OLD.requested_by
       OR NEW.created_at IS DISTINCT FROM OLD.created_at THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batch identity columns are write-once';
    END IF;
    IF OLD.status IN ({BATCH_TERMINAL}) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower import batch % is final (status %)',
            OLD.batch_id, OLD.status;
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
        (OLD.status = 'awaiting_release' AND NEW.status IN
            ('validating', 'rejected_duplicate', 'rejected_content', 'failed'))
        OR (OLD.status = 'validating' AND NEW.status IN
            ('validated_only', 'processing', 'rejected_duplicate', 'rejected_content', 'failed'))
        OR (OLD.status = 'processing' AND NEW.status IN
            ('completed', 'partially_completed', 'failed'))) THEN
        RAISE EXCEPTION 'D3_INVALID_TRANSITION: tower import batch % -> %',
            OLD.status, NEW.status;
    END IF;
    IF NEW.status IN ({BATCH_TERMINAL}) THEN
        NEW.completed_at := now();
    ELSIF NEW.completed_at IS NOT NULL THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: completed_at is set by the database';
    END IF;
    RETURN NEW;
END;
$$;

CREATE FUNCTION cdr_d3.tower_append_only_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'D3_IMMUTABLE: %.% is append-only (% not allowed)',
        TG_TABLE_SCHEMA, TG_TABLE_NAME, TG_OP;
END;
$$;

CREATE FUNCTION cdr_d3.cell_tower_version_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    mutable text[] := ARRAY['valid_to', 'validity', 'verification_status', 'verified_by',
                            'verified_at', 'verification_note'];
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower versions cannot be deleted (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF (to_jsonb(NEW) - mutable) IS DISTINCT FROM (to_jsonb(OLD) - mutable) THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: tower version columns are write-once (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF NEW.valid_to IS DISTINCT FROM OLD.valid_to AND OLD.valid_to IS NOT NULL THEN
        RAISE EXCEPTION 'D3_IMMUTABLE: valid_to can be set only once (tower_version_id=%)',
            OLD.tower_version_id;
    END IF;
    IF NEW.verification_status IS DISTINCT FROM OLD.verification_status
       OR NEW.verified_by IS DISTINCT FROM OLD.verified_by
       OR NEW.verification_note IS DISTINCT FROM OLD.verification_note
       OR NEW.verified_at IS DISTINCT FROM OLD.verified_at THEN
        IF NEW.verified_by IS NULL THEN
            RAISE EXCEPTION 'D3_VERIFICATION: a verification change needs an actor';
        END IF;
        -- The log writer records status, actor and note changes; a change of verified_at
        -- alone would not be logged, so it is refused (no silent verification changes).
        IF NEW.verification_status IS NOT DISTINCT FROM OLD.verification_status
           AND NEW.verified_by IS NOT DISTINCT FROM OLD.verified_by
           AND NEW.verification_note IS NOT DISTINCT FROM OLD.verification_note THEN
            RAISE EXCEPTION 'D3_VERIFICATION: verified_at changes only with a logged verification change';
        END IF;
        NEW.verified_at := now();
    END IF;
    RETURN NEW;
END;
$$;

-- Runs with the owner's rights so d3_app never needs (and has no) INSERT on the log.
CREATE FUNCTION cdr_d3.cell_tower_verification_log_writer() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = pg_catalog AS $$
BEGIN
    IF NEW.verification_status IS DISTINCT FROM OLD.verification_status
       OR NEW.verified_by IS DISTINCT FROM OLD.verified_by
       OR NEW.verification_note IS DISTINCT FROM OLD.verification_note THEN
        INSERT INTO cdr_d3.cell_tower_verification_log
            (tower_version_id, old_status, new_status, note, actor)
        VALUES (NEW.tower_version_id, OLD.verification_status, NEW.verification_status,
                NEW.verification_note, NEW.verified_by);
    END IF;
    RETURN NULL;
END;
$$;
REVOKE ALL ON FUNCTION cdr_d3.cell_tower_verification_log_writer() FROM PUBLIC;

CREATE TRIGGER trg_tower_import_batch_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.tower_import_batch FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_import_batch_guard();
CREATE TRIGGER trg_tower_import_error_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.tower_import_error FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_append_only_guard();
CREATE TRIGGER trg_cell_tower_version_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.cell_tower_version FOR EACH ROW EXECUTE FUNCTION cdr_d3.cell_tower_version_guard();
CREATE TRIGGER trg_cell_tower_version_verification_log AFTER UPDATE
    ON cdr_d3.cell_tower_version FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.cell_tower_verification_log_writer();
CREATE TRIGGER trg_cell_tower_verification_log_guard BEFORE UPDATE OR DELETE
    ON cdr_d3.cell_tower_verification_log FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.tower_append_only_guard();
CREATE FUNCTION cdr_d3.tower_import_batch_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.status IS DISTINCT FROM 'awaiting_release'
       OR NEW.completed_at IS NOT NULL
       OR NEW.duplicate_of_batch_id IS NOT NULL
       OR NEW.count_total <> 0 OR NEW.count_accepted <> 0 OR NEW.count_rejected <> 0
       OR NEW.count_warnings <> 0 OR NEW.count_new_versions <> 0
       OR NEW.count_closed_versions <> 0 OR NEW.count_unchanged <> 0 THEN
        RAISE EXCEPTION 'D3_INVALID_INSERT: a tower import batch must start as awaiting_release';
    END IF;
    IF NOT EXISTS (SELECT 1 FROM cdr_d3.d3_file_object f
                   WHERE f.file_id = NEW.file_id AND f.purpose = 'tower_source') THEN
        RAISE EXCEPTION 'D3_INVALID_INSERT: a tower import batch needs a tower_source file';
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END;
$$;

CREATE FUNCTION cdr_d3.cell_tower_version_insert_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    IF NEW.verification_status IS DISTINCT FROM 'unverified'
       OR NEW.verified_by IS NOT NULL
       OR NEW.verified_at IS NOT NULL
       OR NEW.verification_note IS NOT NULL THEN
        RAISE EXCEPTION 'D3_VERIFICATION: a new tower version must start unverified';
    END IF;
    NEW.created_at := now();
    RETURN NEW;
END;
$$;

CREATE FUNCTION cdr_d3.tower_set_recorded_at() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    NEW.recorded_at := now();
    RETURN NEW;
END;
$$;

CREATE TRIGGER trg_tower_import_batch_insert_guard BEFORE INSERT
    ON cdr_d3.tower_import_batch FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.tower_import_batch_insert_guard();
CREATE TRIGGER trg_cell_tower_version_insert_guard BEFORE INSERT
    ON cdr_d3.cell_tower_version FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.cell_tower_version_insert_guard();
CREATE TRIGGER trg_tower_import_error_recorded_at BEFORE INSERT
    ON cdr_d3.tower_import_error FOR EACH ROW EXECUTE FUNCTION cdr_d3.tower_set_recorded_at();
CREATE TRIGGER trg_cell_tower_verification_log_recorded_at BEFORE INSERT
    ON cdr_d3.cell_tower_verification_log FOR EACH ROW
    EXECUTE FUNCTION cdr_d3.tower_set_recorded_at();
"""  # noqa: S608

TABLES = (
    "tower_import_batch",
    "tower_import_error",
    "cell_tower_version",
    "cell_tower_verification_log",
)

GRANTS_SQL = f"""
REVOKE ALL ON cdr_d3.tower_import_batch, cdr_d3.tower_import_error, cdr_d3.cell_tower_version,
    cdr_d3.cell_tower_verification_log FROM PUBLIC, {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.tower_import_batch TO {APP_ROLE};
GRANT UPDATE (status, duplicate_of_batch_id, count_total, count_accepted, count_rejected,
    count_warnings, count_new_versions, count_closed_versions, count_unchanged, failure_reason)
    ON cdr_d3.tower_import_batch TO {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.tower_import_error TO {APP_ROLE};
GRANT SELECT, INSERT ON cdr_d3.cell_tower_version TO {APP_ROLE};
GRANT UPDATE (valid_to, verification_status, verified_by, verification_note)
    ON cdr_d3.cell_tower_version TO {APP_ROLE};
GRANT SELECT ON cdr_d3.cell_tower_verification_log TO {APP_ROLE};
"""

DATA_SQL = (
    "SELECT (SELECT count(*) FROM cdr_d3.tower_import_batch)"
    " + (SELECT count(*) FROM cdr_d3.cell_tower_version)"
)


def upgrade() -> None:
    # DR-09: trusted extension, created by d3_owner (no superuser) in the D3 schema.
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist WITH SCHEMA cdr_d3")
    op.execute(CREATE_TABLES_SQL)
    op.execute(GUARDS_SQL)
    for table in TABLES:
        op.execute(
            f"CREATE TRIGGER trg_{table}_no_truncate BEFORE TRUNCATE ON cdr_d3.{table}"
            " FOR EACH STATEMENT EXECUTE FUNCTION cdr_d3.d3_forbid_truncate()"
        )
    op.execute(GRANTS_SQL)


def _data_loss_allowed() -> bool:
    from alembic import context

    x_args = context.get_x_argument(as_dictionary=True)
    return (
        x_args.get("allow_data_loss") == "true"
        or context.config.attributes.get("allow_data_loss") is True
    )


def downgrade() -> None:
    # Tower versions and import batches are evidence-relevant history (same policy as 0002/0003).
    rows = op.get_bind().exec_driver_sql(DATA_SQL).scalar()
    if rows and not _data_loss_allowed():
        raise RuntimeError(
            f"Refusing to downgrade 0004_d3_01: {rows} tower import batch(es)/tower version(s) "
            "would be discarded. Re-run with -x allow_data_loss=true only if this loss is "
            "authorised."
        )
    for table in reversed(TABLES):
        op.execute(f"DROP TABLE cdr_d3.{table}")
    for function in (
        "tower_set_recorded_at",
        "cell_tower_version_insert_guard",
        "tower_import_batch_insert_guard",
        "cell_tower_verification_log_writer",
        "cell_tower_version_guard",
        "tower_append_only_guard",
        "tower_import_batch_guard",
    ):
        op.execute(f"DROP FUNCTION IF EXISTS cdr_d3.{function}()")
    # Drop btree_gist only when this migration's placement (schema cdr_d3) is the one present.
    op.execute(
        "DO $$ BEGIN IF EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'"
        " AND extnamespace = 'cdr_d3'::regnamespace) THEN DROP EXTENSION btree_gist; END IF;"
        " END $$"
    )
