"""Create cases from the import UI and resolve database-granted case access (provisional, #22)."""

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.cdr.models import CaseAccess, CaseRegistry, ImportBatch
from app.cdr.security.auth import Principal
from app.cdr.services.upload_service import UploadRejected, _validate_case_id


class CaseError(Exception):
    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status_code, self.code, self.message = status_code, code, message


def granted_case_ids(session: Session, subject: str) -> frozenset[str]:
    return frozenset(session.scalars(select(CaseAccess.case_id).where(CaseAccess.subject == subject)))


def create_case(session: Session, case_id: str, principal: Principal) -> CaseRegistry:
    """Register `case_id` (the #37 format rules) and grant its creator access.

    A case ID that already exists — in the registry, in any import, or in the caller's own token
    — is refused (409), comparing without regard to letter case. Taking over an existing case
    could otherwise grant access to another team's imports."""
    try:
        _validate_case_id(case_id)
    except UploadRejected as exc:
        raise CaseError(422, exc.code, exc.message) from exc
    key = case_id.lower()
    if any(c.lower() == key for c in principal.case_ids):
        raise CaseError(409, "CASE_EXISTS", f"Case '{case_id}' already exists and is available to you.")
    exists = (session.scalar(select(func.count()).select_from(CaseRegistry)
                             .where(func.lower(CaseRegistry.case_id) == key))
              or session.scalar(select(func.count()).select_from(ImportBatch)
                                .where(func.lower(ImportBatch.case_id) == key)))
    if exists:
        raise CaseError(409, "CASE_EXISTS", f"Case '{case_id}' already exists.")
    case = CaseRegistry(case_id=case_id, created_by=principal.subject)
    session.add(case)
    try:
        session.flush()  # the registry row must exist before the access row references it
        session.add(CaseAccess(case_id=case_id, subject=principal.subject, granted_by=principal.subject))
        session.commit()
    except IntegrityError as exc:  # concurrent creation of the same ID (unique lower(case_id))
        session.rollback()
        raise CaseError(409, "CASE_EXISTS", f"Case '{case_id}' already exists.") from exc
    return case
