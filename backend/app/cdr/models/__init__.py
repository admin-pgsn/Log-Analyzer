"""ORM models (design: docs/03-database-design.md).

Every model is imported here so that `Base.metadata` is complete when Alembic
autogenerates or checks migrations.
"""

from app.cdr.models.case_registry import CaseAccess, CaseRegistry
from app.cdr.models.cdr_record import CdrRecord
from app.cdr.models.custody_event import CustodyEvent
from app.cdr.models.duplicate_detection import DuplicateDetection
from app.cdr.models.import_batch import ImportBatch
from app.cdr.models.record_identity import RecordIdentity
from app.cdr.models.source_file import SourceFile
from app.cdr.models.validation_error import ImportValidationError

__all__ = [
    "CaseAccess",
    "CaseRegistry",
    "RecordIdentity",
    "CdrRecord",
    "CustodyEvent",
    "DuplicateDetection",
    "ImportBatch",
    "SourceFile",
    "ImportValidationError",
]
