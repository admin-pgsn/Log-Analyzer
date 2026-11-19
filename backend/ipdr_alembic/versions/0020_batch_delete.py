"""Delete an uploaded file from Upload data (owner request 2026-11-11, section E8).

The owner wants a Delete button next to Details for every uploaded file. Evidence stays append-only for the app role
(no DELETE grant, UPDATE rejected by trigger), so deletion runs only through one audited database function:

* ``ingest_batches``:
  * new status ``deleted`` and the columns ``deleted_at``, ``deleted_by``, ``delete_reason`` (all set exactly when
    the status is ``deleted``);
  * the custody record itself is **kept** (DELETE on ``ingest_batches`` stays forbidden): the tombstone keeps the
    file name, SHA-256, who received it and who deleted it, when and why;
  * custody guard v4: a ``completed`` or ``failed`` batch may change once, to ``deleted``, only when none of its
    records remain, and nothing else may change on that update; a ``deleted`` batch never changes again;
  * the uniqueness of (data kind, SHA-256) now applies to batches that are not deleted, so the same file can be
    uploaded again after it was deleted.
* ``ipdr_delete_batch(batch, deleted_by, reason)`` (SECURITY DEFINER, search_path pinned; EXECUTE for the app role
  only): removes every record loaded from the batch (flows and their threat-intel matches, NAT translations, AAA
  sessions, CDRs, subscriber details, cell sites, device artefacts, flow templates, rejected-line records), removes
  the anomaly detections of the batch's subjects that no longer have any record, marks the batch ``deleted`` and
  returns the counts. The caller writes the audit entry in the same transaction and removes the evidence copy.

Not removed: the case the workbook opened, GeoIP / threat-intel reference data (shared between uploads and loaded
idempotently), anomaly runs (history), exports already made (signed files) and the audit ledger.

Revision ID: 0020_batch_delete
Revises: 0019_case_workbook
Create Date: 2026-11-11
"""
from __future__ import annotations

import sqlalchemy as sa
from alembic import context, op

revision = "0020_batch_delete"
down_revision = "0019_case_workbook"
branch_labels = None
depends_on = None

OLD_STATUSES = ("received", "parsing", "completed", "failed")
NEW_STATUSES = OLD_STATUSES + ("deleted",)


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

CUSTODY_FIELDS_CHANGED = """
               NEW.id IS DISTINCT FROM OLD.id
               OR NEW.operator_id IS DISTINCT FROM OLD.operator_id
               OR NEW.source_kind IS DISTINCT FROM OLD.source_kind
               OR NEW.data_kind IS DISTINCT FROM OLD.data_kind
               OR NEW.original_filename IS DISTINCT FROM OLD.original_filename
               OR NEW.file_size_bytes IS DISTINCT FROM OLD.file_size_bytes
               OR NEW.sha256 IS DISTINCT FROM OLD.sha256
               OR NEW.legal_ref IS DISTINCT FROM OLD.legal_ref
               OR NEW.received_by IS DISTINCT FROM OLD.received_by
               OR NEW.received_at IS DISTINCT FROM OLD.received_at
               OR NEW.transport IS DISTINCT FROM OLD.transport
               OR NEW.storage_path IS DISTINCT FROM OLD.storage_path
               OR NEW.created_at IS DISTINCT FROM OLD.created_at"""

PROCESSING_FIELDS_CHANGED = """
               NEW.parser_name IS DISTINCT FROM OLD.parser_name
               OR NEW.parser_version IS DISTINCT FROM OLD.parser_version
               OR NEW.parser_definition_id IS DISTINCT FROM OLD.parser_definition_id
               OR NEW.attempt IS DISTINCT FROM OLD.attempt
               OR NEW.records_received IS DISTINCT FROM OLD.records_received
               OR NEW.records_parsed IS DISTINCT FROM OLD.records_parsed
               OR NEW.records_rejected IS DISTINCT FROM OLD.records_rejected
               OR NEW.error_detail IS DISTINCT FROM OLD.error_detail
               OR NEW.started_at IS DISTINCT FROM OLD.started_at
               OR NEW.completed_at IS DISTINCT FROM OLD.completed_at"""


def _guard(with_delete: bool) -> str:
    """Guard v4 (with_delete) or v3 (0012, restored on downgrade)."""
    delete_rule = f"""
    IF OLD.status = 'deleted' THEN
        RAISE EXCEPTION 'ingest batch % is deleted, and can no longer change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status = 'deleted' THEN
        IF OLD.status NOT IN ('completed', 'failed') THEN
            RAISE EXCEPTION 'ingest batch % is %; only a completed or failed batch can be deleted', OLD.id, OLD.status
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF {CUSTODY_FIELDS_CHANGED}
               OR {PROCESSING_FIELDS_CHANGED} THEN
            RAISE EXCEPTION 'deleting ingest batch % may only set the deletion fields', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        IF EXISTS (SELECT 1 FROM ipdr_flow WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM nat_translation WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM aaa_session WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM cdr_record WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM subscriber_profile WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM cell_site WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM device_artefact WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM flow_template WHERE ingest_batch_id = OLD.id)
           OR EXISTS (SELECT 1 FROM ingest_rejects WHERE batch_id = OLD.id) THEN
            RAISE EXCEPTION 'ingest batch % still has records; delete it with ipdr_delete_batch()', OLD.id
                USING ERRCODE = 'restrict_violation';
        END IF;
        RETURN NEW;
    END IF;""" if with_delete else ""
    return f"""
CREATE OR REPLACE FUNCTION ipdr_ingest_batches_guard() RETURNS trigger
LANGUAGE plpgsql AS $$
DECLARE
    is_retry boolean;
BEGIN
    IF TG_OP = 'DELETE' THEN
        RAISE EXCEPTION 'DELETE on table ingest_batches is not allowed: custody records are permanent'
            USING ERRCODE = 'restrict_violation';
    END IF;{delete_rule}
    IF OLD.status = 'completed' THEN
        RAISE EXCEPTION 'ingest batch % is completed, and can no longer change', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF {CUSTODY_FIELDS_CHANGED} THEN
        RAISE EXCEPTION 'custody fields of ingest batch % are immutable', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;

    is_retry := OLD.status = 'failed' AND NEW.status = 'parsing';
    IF OLD.status = 'failed' AND NOT is_retry THEN
        RAISE EXCEPTION 'ingest batch % is failed; it can only be retried (failed -> parsing)', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt + 1 THEN
        RAISE EXCEPTION 'retry of ingest batch % must increase attempt from % to %', OLD.id, OLD.attempt, OLD.attempt + 1
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND NEW.attempt IS DISTINCT FROM OLD.attempt THEN
        RAISE EXCEPTION 'attempt of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND (
           (OLD.parser_name IS NOT NULL AND NEW.parser_name IS DISTINCT FROM OLD.parser_name)
        OR (OLD.parser_version IS NOT NULL AND NEW.parser_version IS DISTINCT FROM OLD.parser_version)) THEN
        RAISE EXCEPTION 'parser identity of ingest batch % is already set', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NOT is_retry AND NEW.parser_definition_id IS DISTINCT FROM OLD.parser_definition_id THEN
        RAISE EXCEPTION 'parser definition of ingest batch % changes only on retry', OLD.id
            USING ERRCODE = 'restrict_violation';
    END IF;
    IF NEW.status IS DISTINCT FROM OLD.status AND NOT (
           (OLD.status = 'received' AND NEW.status IN ('parsing', 'failed'))
        OR (OLD.status = 'parsing' AND NEW.status IN ('completed', 'failed'))
        OR is_retry) THEN
        RAISE EXCEPTION 'ingest batch status cannot change from % to %', OLD.status, NEW.status
            USING ERRCODE = 'restrict_violation';
    END IF;
    RETURN NEW;
END
$$
"""


DELETE_FUNCTION = """
CREATE FUNCTION ipdr_delete_batch(p_batch uuid, p_by text, p_reason text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public, pg_temp AS $$
DECLARE
    b record;
    n bigint;
    counts jsonb := '{}'::jsonb;
    t text;
BEGIN
    IF p_by IS NULL OR btrim(p_by) = '' OR p_reason IS NULL OR length(btrim(p_reason)) < 5 THEN
        RAISE EXCEPTION 'deleting a batch needs the user and a reason of at least 5 characters'
            USING ERRCODE = 'check_violation';
    END IF;
    SELECT id, status INTO b FROM ingest_batches WHERE id = p_batch FOR UPDATE;
    IF NOT FOUND THEN
        RAISE EXCEPTION 'no ingest batch %', p_batch USING ERRCODE = 'no_data_found';
    END IF;
    IF b.status NOT IN ('completed', 'failed') THEN
        RAISE EXCEPTION 'ingest batch % is %; only a completed or failed batch can be deleted', p_batch, b.status
            USING ERRCODE = 'restrict_violation';
    END IF;

    -- Subjects whose anomaly detections may lose their evidence (anomaly subjects: msisdn | imsi | subscriber_ip).
    DROP TABLE IF EXISTS ipdr_deleted_subjects;
    CREATE TEMP TABLE ipdr_deleted_subjects (subject_type text, subject_value text) ON COMMIT DROP;
    INSERT INTO ipdr_deleted_subjects
        SELECT DISTINCT 'msisdn', msisdn FROM ipdr_flow WHERE ingest_batch_id = p_batch AND msisdn IS NOT NULL
        UNION SELECT DISTINCT 'msisdn', msisdn FROM aaa_session WHERE ingest_batch_id = p_batch AND msisdn IS NOT NULL
        UNION SELECT DISTINCT 'imsi', imsi FROM ipdr_flow WHERE ingest_batch_id = p_batch AND imsi IS NOT NULL
        UNION SELECT DISTINCT 'imsi', imsi FROM aaa_session WHERE ingest_batch_id = p_batch AND imsi IS NOT NULL
        UNION SELECT DISTINCT 'subscriber_ip', host(subscriber_ip) FROM ipdr_flow
              WHERE ingest_batch_id = p_batch AND subscriber_ip IS NOT NULL;

    DELETE FROM ti_match m USING ipdr_flow f
     WHERE f.ingest_batch_id = p_batch AND m.event_id = f.event_id AND m.session_start = f.session_start;
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('ti_match', n);

    FOREACH t IN ARRAY ARRAY['ipdr_flow', 'nat_translation', 'aaa_session', 'cdr_record', 'subscriber_profile',
                             'cell_site', 'device_artefact', 'flow_template'] LOOP
        EXECUTE format('DELETE FROM public.%I WHERE ingest_batch_id = $1', t) USING p_batch;
        GET DIAGNOSTICS n = ROW_COUNT;
        counts := counts || jsonb_build_object(t, n);
    END LOOP;
    DELETE FROM ingest_rejects WHERE batch_id = p_batch;
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('ingest_rejects', n);

    DELETE FROM anomaly a USING ipdr_deleted_subjects s
     WHERE a.subject_type = s.subject_type AND a.subject_value = s.subject_value
       AND NOT (CASE s.subject_type
           WHEN 'msisdn' THEN EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.msisdn = s.subject_value)
                           OR EXISTS (SELECT 1 FROM aaa_session x WHERE x.msisdn = s.subject_value)
           WHEN 'imsi' THEN EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.imsi = s.subject_value)
                         OR EXISTS (SELECT 1 FROM aaa_session x WHERE x.imsi = s.subject_value)
           ELSE EXISTS (SELECT 1 FROM ipdr_flow f WHERE f.subscriber_ip = s.subject_value::inet)
       END);
    GET DIAGNOSTICS n = ROW_COUNT;
    counts := counts || jsonb_build_object('anomaly', n);

    UPDATE ingest_batches SET status = 'deleted', deleted_at = now(), deleted_by = left(btrim(p_by), 200),
                              delete_reason = left(btrim(p_reason), 500)
     WHERE id = p_batch;
    RETURN counts;
END
$$
"""


def upgrade() -> None:
    role = context.config.attributes["ipdr_app_role"]
    op.add_column("ingest_batches", sa.Column("deleted_at", sa.DateTime(timezone=True)))
    op.add_column("ingest_batches", sa.Column("deleted_by", sa.String(200)))
    op.add_column("ingest_batches", sa.Column("delete_reason", sa.String(500)))
    op.drop_constraint(op.f("ck_ingest_batches_status"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_status"), "ingest_batches", "status IN " + str(NEW_STATUSES))
    op.create_check_constraint(
        op.f("ck_ingest_batches_deleted_has_details"), "ingest_batches",
        "(status = 'deleted') = (deleted_at IS NOT NULL AND deleted_by IS NOT NULL AND delete_reason IS NOT NULL)")
    op.drop_constraint("uq_ingest_batches_data_kind_sha256", "ingest_batches", type_="unique")
    op.create_index("uq_ingest_batches_data_kind_sha256", "ingest_batches", ["data_kind", "sha256"], unique=True,
                    postgresql_where=sa.text("status <> 'deleted'"))
    op.execute(_guard(True))
    op.execute(_in_schema(DELETE_FUNCTION))
    op.execute("REVOKE ALL ON FUNCTION ipdr_delete_batch(uuid, text, text) FROM PUBLIC")
    op.execute(f'GRANT EXECUTE ON FUNCTION ipdr_delete_batch(uuid, text, text) TO "{role}"')


def downgrade() -> None:
    conn = op.get_bind()
    if conn.execute(sa.text("SELECT count(*) FROM ingest_batches WHERE status = 'deleted'")).scalar():
        raise RuntimeError("cannot downgrade below 0020_batch_delete: deleted batches exist (their files' records are "
                           "gone and the same file may have been uploaded again)")
    op.execute("DROP FUNCTION ipdr_delete_batch(uuid, text, text)")
    op.execute(_guard(False))
    op.drop_index("uq_ingest_batches_data_kind_sha256", table_name="ingest_batches")
    op.create_unique_constraint("uq_ingest_batches_data_kind_sha256", "ingest_batches", ["data_kind", "sha256"])
    op.drop_constraint(op.f("ck_ingest_batches_deleted_has_details"), "ingest_batches", type_="check")
    op.drop_constraint(op.f("ck_ingest_batches_status"), "ingest_batches", type_="check")
    op.create_check_constraint(op.f("ck_ingest_batches_status"), "ingest_batches", "status IN " + str(OLD_STATUSES))
    op.drop_column("ingest_batches", "delete_reason")
    op.drop_column("ingest_batches", "deleted_by")
    op.drop_column("ingest_batches", "deleted_at")
