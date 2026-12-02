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

# The location & reports part's models (they register on their own declarative base, db/location_base.py: a separate Alembic chain).
from app.cdr.models.event_outbox import (
    DeliveryLogAction,
    EventOutbox,
    OutboxDeliveryLog,
    OutboxEventKind,
    OutboxStatus,
)
from app.cdr.models.file_object import FileObject, FilePurpose, FileStatus, ScanStatus
from app.cdr.models.finding import AnalystNote, LocationFinding
from app.cdr.models.summary_final import SummaryFinal
from app.cdr.models.tower import (
    CellTowerVerificationLog,
    CellTowerVersion,
    TowerImportBatch,
    TowerImportError,
)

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
    "AnalystNote",
    "LocationFinding",
    "CellTowerVerificationLog",
    "CellTowerVersion",
    "DeliveryLogAction",
    "EventOutbox",
    "FileObject",
    "FilePurpose",
    "FileStatus",
    "OutboxDeliveryLog",
    "OutboxEventKind",
    "SummaryFinal",
    "OutboxStatus",
    "ScanStatus",
    "TowerImportBatch",
    "TowerImportError",
]
