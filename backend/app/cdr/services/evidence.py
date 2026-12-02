"""D3-13 evidence verification (Phase 1, development).

* D3-stored files (reports; DR-07 APPROVED: ``POST /api/cdr/evidence/{id}/verifications``,
  the case is resolved from the STORED record): a full verified read through
  ``FileStore.open_verified`` (plaintext SHA-256 and ciphertext SHA-256 against the stored
  record). A mismatch is recorded by the Phase 0 store as ``file.integrity_failure``.
* Source evidence of Developer 1 (C-04, PROPOSED): the original bytes are streamed through
  the gateway and hashed; compared with the recorded SHA-256. Case-scoped route (DR-11 PENDING
  for evidence id namespaces / case resolution).

* Tower source files (owner decision O8, 2026-11-08): the stored source file of a tower import
  batch (not case data) is verified the same way, protected by ``cdr.d3.tower.verify``; the
  verifier's effective human identity must differ from the uploader's (independent check).

Consistency with release (2026-11-09 hardening): a stored-file verification runs in ONE
transaction holding ``SELECT ... FOR SHARE`` on the ``file_object`` row while it reads the
status, chooses the storage area (``quarantine/`` -> method ``d3_file_store_quarantined_read``,
``objects/`` -> ``d3_file_store_verified_read``), streams the file and appends its custody
event. Release takes ``FOR UPDATE`` on the same row, so the two are serialised.

Concurrency (2026-11-09, D3-13 gaps): a case verification (stored file or C-04 source
evidence) first takes a transaction-scoped TRY advisory lock on
``evidence_verification_run:file:<file_id>`` or
``evidence_verification_run:source:<case_id>/<evidence_id>`` (case-scoped). If another
verification of the same evidence holds it, the request is refused with
``verification_in_progress`` (HTTP 409) before anything is read or recorded.

Mismatch alerting: a ``fail`` result also writes the AUDIT event
``evidence.verification_failed`` (``severity: high``) in the SAME transaction as the custody
event (both or neither), and schedules a C-12 notification through the existing gateway
notifier, sent only after commit (decision O-10); a failed delivery is recorded as
``notification.failed`` by ``deliver_notification`` and never changes the verification.
Hash comparisons are constant-time (``hashes_equal``).

Read-only: evidence is never modified, repaired or replaced. Every verification is written
as an append-only ``evidence.verified`` event to D3's outbox (immutable, Phase 0 guard); the
history is read from there. ``evidence.verified`` is a CUSTODY event (owner decision P1-B9,
Option A) written by the separate Phase 1 custody writer; the frozen Phase 0 writer is unchanged.
"""

from __future__ import annotations

import hashlib
import logging
import uuid
from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import func, select, text

from app.cdr.domain.hashing import hashes_equal
from app.cdr.integrations.models import Notification, Severity
from app.cdr.integrations.notifications import schedule_after_commit
from app.cdr.integrations.sources import CallerContext, SourceError
from app.cdr.models.file_object import FileObject, FileStatus
from app.cdr.models.tower import TowerImportBatch
from app.cdr.outbox.custody_extension import append_custody_event
from app.cdr.outbox.writer import append_event
from app.cdr.security.context import SecurityContext
from app.cdr.security.operations import ProtectedOperation
from app.cdr.services.errors import ServiceDenied, ServiceRefused
from app.cdr.storage.errors import FileIntegrityError, FileMissing, InvalidFileState

logger = logging.getLogger("d3.evidence")


class VerificationEvent(StrEnum):
    VERIFIED = "evidence.verified"  # custody event (Phase 1 custody writer, P1-B9 Option A)


class EvidenceAuditEvent(StrEnum):
    """Audit (not custody) events of D3-13, defined here so the frozen Phase 0 writer stays
    unchanged (same approach as ``notification.failed``)."""

    VERIFICATION_FAILED = "evidence.verification_failed"  # severity high


ALERT_SEVERITY = Severity.HIGH


class VerificationMethod(StrEnum):
    """``details.method`` of an ``evidence.verified`` event (which store area was read).

    ``FINAL_STORE`` keeps its historical value: every event recorded with it before
    2026-11-09 was either a final-store read or (tower source files only) a quarantine read
    mislabelled with it; past events are never rewritten.
    """

    # A no-read attempt (status not eligible, reason ``file_status_<status>``) records
    # ``method: null`` (``NO_READ``) - the same null-for-not-applicable convention as
    # ``reason`` on a pass and ``observed_sha256`` when nothing was observed.
    FINAL_STORE = "d3_file_store_verified_read"  # FileStore.open_verified (objects/)
    QUARANTINE = "d3_file_store_quarantined_read"  # FileStore.open_quarantined (quarantine/)
    C04_STREAM = "c04_stream_sha256"


NO_READ = None  # details.method of an attempt that read no file (status not eligible)


def _append(session, ctx: SecurityContext, aggregate, target_type, target_id, case_id, details):
    return append_custody_event(
        session,
        event_type=VerificationEvent.VERIFIED,
        aggregate_key=aggregate,
        actor=ctx.principal.subject_id,
        target_type=target_type,
        target_id=target_id,
        case_id=case_id,
        details=details
        | {
            "request_id": ctx.request_id,
            "principal_kind": ctx.principal.kind.value,
            "on_behalf_of": ctx.principal.on_behalf_of,
        },
    )


def _same_sha256(observed: str | None, expected: str | None) -> bool:
    """Constant-time equality of two hex digests; anything missing or malformed never matches."""
    if not isinstance(observed, str) or not isinstance(expected, str):
        return False
    try:
        return hashes_equal(observed, expected)
    except UnicodeEncodeError:
        return False


def _try_lock_verification(session, kind: str, ref: str) -> bool:
    """Transaction-scoped TRY lock: False if a verification of ``ref`` is already running.

    ``ref`` is the file id (kind ``file``; globally unique, case from the stored row) or
    ``<case_id>/<evidence_id>`` (kind ``source``). The key is separate from the custody
    aggregate key (``evidence_verification:<ref>``), whose blocking lock the outbox writers
    take when appending.
    """
    key = f"evidence_verification_run:{kind}:{ref}"
    return bool(
        session.scalar(select(func.pg_try_advisory_xact_lock(func.hashtextextended(key, 0))))
    )


def _record_mismatch(
    runtime,
    session,
    ctx: SecurityContext,
    verification_id: uuid.UUID,
    target_type: str,
    target_id: str,
    case_id: str | None,
    details: dict,
) -> None:
    """High-severity audit event (same transaction) + notification after commit (C-12)."""
    append_event(
        session,
        event_type=EvidenceAuditEvent.VERIFICATION_FAILED,  # type: ignore[arg-type]
        aggregate_key=f"evidence_alert:{target_id}",
        actor=ctx.principal.subject_id,
        target_type=target_type,
        target_id=target_id,
        case_id=case_id,
        details={
            "severity": ALERT_SEVERITY.value,
            "verification_id": str(verification_id),
            "evidence_kind": details["evidence_kind"],
            "reason": details["reason"],
            "method": details["method"],
            "request_id": ctx.request_id,
        },
    )
    gateway = getattr(runtime, "gateway", None)
    if gateway is None:
        logger.warning("evidence mismatch notification not sent (no integration gateway)")
        return
    try:
        notification = Notification(
            kind=EvidenceAuditEvent.VERIFICATION_FAILED.value,
            severity=ALERT_SEVERITY,
            case_id=case_id,
            reference_type="evidence_verification",
            reference_id=str(verification_id),
            dedup_key=f"evidence_verification_failed:{verification_id}",
            occurred_at=datetime.now(UTC),
        )
    except ValueError:
        # The audit event above is still recorded; the notification would carry invalid data.
        logger.error("evidence mismatch notification not built (code=NOTIFICATION_INVALID)")
        return
    schedule_after_commit(
        session,
        gateway,
        notification,
        sessions=runtime.sessions,
        aggregate_prefix="evidence_notification",
    )


def _result(event_id, ctx: SecurityContext, details: dict) -> dict:
    return {"verification_id": str(event_id), "verified_by": ctx.principal.subject_id} | details


def _history_item(payload: dict) -> dict:
    return {
        "verification_id": payload["event_id"],
        "verified_at": payload["occurred_at"],
        "verified_by": payload["actor"],
    } | payload["details"]


def _lock_file_for_read(session, file_id: uuid.UUID) -> FileObject | None:
    """``SELECT ... FOR SHARE`` on the file row, held until the caller's transaction ends.

    Every status change of a stored file (release, rejection, failure, finalisation) takes
    ``FOR UPDATE`` on the same row, which conflicts with ``FOR SHARE``: while the lock is held
    the status, storage path and recorded hashes cannot change, and the file is not moved.
    A verifier that waits for a concurrent release re-reads the COMMITTED row (READ
    COMMITTED), so it sees the released status. Concurrent verifications do not block each
    other (``FOR SHARE`` is compatible with itself).
    """
    return session.get(FileObject, file_id, with_for_update={"read": True})


def _hash_read(opener, file_id: uuid.UUID, actor: str, expected: str | None) -> dict:
    """Full verified read through the store (pinned, authenticated); never raises for data."""
    observed = None
    size = 0
    digest = hashlib.sha256()
    try:
        with opener(file_id, actor=actor) as dl:
            for chunk in dl.iter_chunks():
                digest.update(chunk)
                size += len(chunk)
        observed = digest.hexdigest()
        result = "pass" if _same_sha256(observed, expected) else "fail"
        reason = None if result == "pass" else "hash_mismatch"
    except FileIntegrityError:
        result, reason = "fail", "integrity_check_failed"
    except (FileMissing, InvalidFileState):
        result, reason = "unavailable", "stored_file_unavailable"
    return {
        "result": result,
        "reason": reason,
        "observed_sha256": observed,
        "size_bytes": size,
    }


class EvidenceService:
    def __init__(self, runtime) -> None:
        self._runtime = runtime

    # ------------------------------------------------------------------ D3 files
    def case_of_file(self, file_id: uuid.UUID) -> str | None:
        with self._runtime.sessions() as session:
            row = session.get(FileObject, file_id)
            return row.case_id if row else None

    def verify_file(self, ctx: SecurityContext, file_id: uuid.UUID) -> dict:
        with self._runtime.sessions() as session:
            row = session.get(FileObject, file_id)
            if row is None or row.case_id is None:
                raise ServiceRefused("evidence_not_found")
            case_id = row.case_id

        if not ctx.allowed(ProtectedOperation.EVIDENCE_VERIFY, case_id):
            raise ServiceDenied("evidence.verify")

        # One transaction: status decision, verified read and custody event under FOR SHARE.
        with self._runtime.sessions.begin() as session:
            if not _try_lock_verification(session, "file", str(file_id)):
                raise ServiceRefused("verification_in_progress")
            row = _lock_file_for_read(session, file_id)
            if row is None or row.case_id != case_id:
                raise ServiceRefused("evidence_not_found")
            expected, status, purpose = row.content_sha256, row.status, row.purpose
            if status != FileStatus.FINAL.value:
                read = {
                    "result": "unavailable",
                    "reason": f"file_status_{status}",
                    "observed_sha256": None,
                    "size_bytes": 0,
                }
            else:
                read = _hash_read(
                    self._runtime.store.open_verified, file_id, ctx.principal.subject_id, expected
                )
            if read["result"] == "fail":
                logger.error("evidence verification failed (code=EVIDENCE_INTEGRITY_FAILURE)")
            details = {
                "evidence_kind": f"d3_{purpose}",
                "result": read["result"],
                "reason": read["reason"],
                "expected_sha256": expected,
                "observed_sha256": read["observed_sha256"],
                "size_bytes": read["size_bytes"],
                "method": (
                    VerificationMethod.FINAL_STORE.value
                    if status == FileStatus.FINAL.value
                    else NO_READ
                ),
            }
            event_id = _append(
                session,
                ctx,
                f"evidence_verification:{file_id}",
                "file",
                str(file_id),
                case_id,
                details,
            )
            if read["result"] == "fail":
                _record_mismatch(
                    self._runtime, session, ctx, event_id, "file", str(file_id), case_id, details
                )
        return _result(event_id, ctx, details)

    # ------------------------------------------------------------------ tower source files (O8)
    def verify_tower_source(self, ctx: SecurityContext, batch_id: uuid.UUID) -> dict:
        """Independent integrity check of a tower import batch's stored source file.

        The file row is locked ``FOR SHARE`` for the whole check, so a concurrent release
        (``FOR UPDATE`` on the same row) either completes before the status is read - the file
        is then read from the final store - or waits until the verification has been recorded.
        The storage area read is always the one that matches the status that was read.
        """
        from app.cdr.services.tower_import import effective_identity

        if not ctx.allowed(ProtectedOperation.TOWER_VERIFY, None):
            raise ServiceDenied("tower.verify")
        verifier, _via = effective_identity(ctx)
        with self._runtime.sessions() as session:
            batch = session.get(TowerImportBatch, batch_id)
            if batch is None:
                raise ServiceRefused("batch_not_found")
            uploader, file_id = batch.requested_by, batch.file_id
        if verifier == uploader:
            raise ServiceDenied("the uploader cannot verify their own source file")

        store = self._runtime.store
        with self._runtime.sessions.begin() as session:
            row = _lock_file_for_read(session, file_id)
            if row is None:
                raise ServiceRefused("evidence_not_found")
            expected, status = row.content_sha256, row.status
            if status == FileStatus.QUARANTINED.value:
                opener, method = store.open_quarantined, VerificationMethod.QUARANTINE
            elif status == FileStatus.FINAL.value:
                opener, method = store.open_verified, VerificationMethod.FINAL_STORE
            else:
                opener, method = None, None  # no read is performed -> method NO_READ (null)
            if opener is None:
                read = {
                    "result": "unavailable",
                    "reason": f"file_status_{status}",
                    "observed_sha256": None,
                    "size_bytes": 0,
                }
            else:
                read = _hash_read(opener, file_id, verifier, expected)
            if read["result"] == "fail":
                logger.error("tower source verification failed (code=EVIDENCE_INTEGRITY_FAILURE)")
            details = {
                "evidence_kind": "d3_tower_source",
                "batch_id": str(batch_id),
                "result": read["result"],
                "reason": read["reason"],
                "expected_sha256": expected,
                "observed_sha256": read["observed_sha256"],
                "size_bytes": read["size_bytes"],
                "method": method.value if method is not None else NO_READ,
                "effective_verifier": verifier,
            }
            event_id = _append(
                session,
                ctx,
                f"evidence_verification:{file_id}",
                "file",
                str(file_id),
                None,
                details,
            )
        return _result(event_id, ctx, details)

    def tower_source_history(self, ctx: SecurityContext, batch_id: uuid.UUID) -> list[dict]:
        if not ctx.allowed(ProtectedOperation.TOWER_READ, None):
            raise ServiceDenied("tower.read")
        with self._runtime.sessions() as session:
            batch = session.get(TowerImportBatch, batch_id)
            if batch is None:
                raise ServiceRefused("batch_not_found")
            rows = session.execute(
                text(
                    "SELECT payload FROM cdr_d3.d3_event_outbox WHERE aggregate_key = :k"
                    " AND payload->>'case_id' IS NULL"
                    " AND payload->'details'->>'evidence_kind' = 'd3_tower_source'"
                    " ORDER BY sequence_no"
                ),
                {"k": f"evidence_verification:{batch.file_id}"},
            ).scalars()
            return [_history_item(p) for p in rows]

    # ------------------------------------------------------------------ C-04 source evidence
    def verify_source(self, ctx: SecurityContext, case_id: str, evidence_id: str) -> dict:
        caller = CallerContext.for_case(ctx, ProtectedOperation.EVIDENCE_VERIFY, case_id)
        expected = observed = None
        size = 0
        # One transaction: in-progress check, streamed hash, custody event (and alert).
        with self._runtime.sessions.begin() as session:
            # C-04 evidence is identified per case (gateway case check; DR-11 PENDING for a
            # global namespace): the lock is case-scoped so cases never block or signal each
            # other. "/" is valid in neither a case id nor an evidence ref (unambiguous key).
            if not _try_lock_verification(session, "source", f"{case_id}/{evidence_id}"):
                raise ServiceRefused("verification_in_progress")
            try:
                with self._runtime.gateway.open_evidence(caller, evidence_id) as reader:
                    expected = reader.meta.recorded_sha256
                    for chunk in reader.iter_chunks():
                        size += len(chunk)
                    observed = reader.sha256_hex()
                result = "pass" if _same_sha256(observed, expected) else "fail"
                reason = None if result == "pass" else "hash_mismatch"
            except SourceError as exc:
                if type(exc).__name__ == "SourceNotFound":
                    raise
                result, reason = "unavailable", "evidence_source_unavailable"
            if result == "fail":
                logger.error(
                    "source evidence verification failed (code=EVIDENCE_INTEGRITY_FAILURE)"
                )
            details = {
                "evidence_kind": "source_evidence_c04",
                "result": result,
                "reason": reason,
                "expected_sha256": expected,
                "observed_sha256": observed,
                "size_bytes": size,
                "method": "c04_stream_sha256",
            }
            event_id = _append(
                session,
                ctx,
                f"evidence_verification:{evidence_id}",
                "evidence",
                evidence_id,
                case_id,
                details,
            )
            if result == "fail":
                _record_mismatch(
                    self._runtime, session, ctx, event_id, "evidence", evidence_id, case_id, details
                )
        return _result(event_id, ctx, details)

    # ------------------------------------------------------------------ history
    def history(self, ctx: SecurityContext, case_id: str, ref: str) -> list[dict]:
        # Reading the history is a READ (cdr.d3.evidence.read), not a verification.
        if not ctx.allowed(ProtectedOperation.EVIDENCE_READ, case_id):
            raise ServiceDenied("evidence.read")
        with self._runtime.sessions() as session:
            rows = session.execute(
                text(
                    "SELECT payload FROM cdr_d3.d3_event_outbox WHERE aggregate_key = :k"
                    " AND payload->>'case_id' = :c ORDER BY sequence_no"
                ),
                {"k": f"evidence_verification:{ref}", "c": case_id},
            ).scalars()
            return [_history_item(p) for p in rows]

    # ------------------------------------------------------------------ single verification
    def _case_verification(self, verification_id: uuid.UUID) -> dict | None:
        """Payload of a CASE-bound ``evidence.verified`` event (None otherwise)."""
        with self._runtime.sessions() as session:
            payload = session.execute(
                text(
                    "SELECT payload FROM cdr_d3.d3_event_outbox WHERE event_id = :id"
                    " AND payload->>'event_type' = :t AND payload->>'case_id' IS NOT NULL"
                ),
                {"id": verification_id, "t": VerificationEvent.VERIFIED.value},
            ).scalar_one_or_none()
        return payload

    def case_of_verification(self, verification_id: uuid.UUID) -> tuple[str, str] | None:
        """(stored case id, evidence ref) of a case-bound verification, for route protection.

        Tower source file verifications are not case data: they are read through
        ``GET /towers/imports/{batch_id}/source-verifications`` (``cdr.d3.tower.read``).
        """
        payload = self._case_verification(verification_id)
        if payload is None:
            return None
        return payload["case_id"], payload["target"]["id"]

    def get_verification(self, ctx: SecurityContext, verification_id: uuid.UUID) -> dict:
        payload = self._case_verification(verification_id)
        if payload is None:
            raise ServiceRefused("verification_not_found")
        case_id = payload["case_id"]
        if not ctx.allowed(ProtectedOperation.EVIDENCE_READ, case_id):
            raise ServiceDenied("evidence.read")
        return _history_item(payload) | {
            "case_id": case_id,
            "evidence_ref": payload["target"]["id"],
            "evidence_ref_type": payload["target"]["type"],
        }
