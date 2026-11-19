"""ORM models (design: docs/03-database-design.md).

Every model is imported here so that `Base.metadata` is complete when Alembic
autogenerates or checks migrations.
"""

from app.models.case_registry import CaseAccess, CaseRegistry
from app.models.cdr_record import CdrRecord
from app.models.custody_event import CustodyEvent
from app.models.duplicate_detection import DuplicateDetection
from app.models.import_batch import ImportBatch
from app.models.record_identity import RecordIdentity
from app.models.source_file import SourceFile
from app.models.validation_error import ImportValidationError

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
