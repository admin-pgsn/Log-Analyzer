"""On-demand integrity verification of a preserved source file.

Re-hashes the stored copy, compares it with the intake SHA-256 and appends an
`integrity_verified` / `integrity_failed` custody event (hash-chained). The file's
processing status is not changed. The source_files row is locked (NOWAIT) so custody
sequence numbers cannot collide with concurrent processing or verification.
"""

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from psycopg.errors import LockNotAvailable
from sqlalchemy import select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.cdr.db.session import APPLICATION_NAME
from app.cdr.models import CustodyEvent, SourceFile
from app.cdr.models.enums import ActorType, CustodyEventType
from app.cdr.security.auth import Principal
from app.cdr.services.custody_service import CustodyChain
from app.cdr.services.evidence_service import LocalEvidenceStore
from app.cdr.services.import_service import ImportNotFound, ProcessingConflict


@dataclass(frozen=True)
class IntegrityResult:
    source_file_id: uuid.UUID
    intact: bool
    expected_sha256: str
    observed_sha256: str | None
    verified_at: datetime
    custody_sequence_number: int


def verify_source_file(session: Session, store: LocalEvidenceStore,
                       source_file_id: uuid.UUID, principal: Principal | None) -> IntegrityResult:
    try:
        try:
            source_file = session.scalars(
                select(SourceFile).where(SourceFile.id == source_file_id)
                .with_for_update(nowait=True).execution_options(populate_existing=True)
            ).one_or_none()
        except OperationalError as exc:
            if isinstance(exc.orig, LockNotAvailable):
                raise ProcessingConflict("FILE_BUSY", "The file is being processed.") from exc
            raise
        if source_file is None:
            raise ImportNotFound

        try:
            observed = store.sha256_of(source_file.storage_key)
        except OSError:
            observed = None
        intact = observed == source_file.sha256
        previous = session.scalars(
            select(CustodyEvent).where(CustodyEvent.source_file_id == source_file.id)
            .order_by(CustodyEvent.sequence_number.desc()).limit(1)
        ).first()
        chain = CustodyChain(source_file_id=source_file.id, case_id=source_file.case_id,
                             import_id=source_file.import_id, actor_type=ActorType.SYSTEM,
                             actor_id=APPLICATION_NAME, previous=previous)
        now = datetime.now(UTC)
        details = {"algorithm": "sha256", "expected_sha256": source_file.sha256,
                   "trigger": "on_demand",
                   "requested_by": principal.subject if principal else None}
        if not intact:
            details["reason"] = "missing" if observed is None else "hash mismatch"
        event = chain.append(
            CustodyEventType.INTEGRITY_VERIFIED if intact else CustodyEventType.INTEGRITY_FAILED,
            occurred_at=now, sha256_observed=observed, details=details,
        )
        session.add(event)
        session.commit()
        return IntegrityResult(source_file.id, intact, source_file.sha256, observed, now,
                               event.sequence_number)
    except BaseException:
        session.rollback()
        raise
