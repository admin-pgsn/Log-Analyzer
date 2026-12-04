"""Report export protection (Step 7, Stage 7.5).

Every export (PDF/XLS/XLSX/CSV, D3-10 in Phase 5) must go through ``authorized_export``,
from a route declared with ``protect(cdr.d3.report.export, ..., export=True)``
(``verified_release`` refuses exports):

* an explicit ``cdr.d3.report.export`` decision on the report's **stored** case (export is
  never implied by read), plus a case decision with action ``export``;
* a justification text validated like outbox replay notes (1-500 characters, no control
  characters, no identifier-like digit runs);
* the requested format must match the report's STORED media type (recorded server-side by
  the report generator); a mismatch is refused (400) and a missing, unknown or non-report
  media type fails closed (409) - in both cases before the file is opened or any custody
  event is written. The client-supplied format is never proof of the stored file type;
* the ``report.exported`` custody event (who, case, report hash, format, decision id,
  justification) written before the first byte; if it cannot be written, nothing is sent;
* verified streaming with ``Repr-Digest``, ``no-store``, ``attachment``, ``nosniff``.

Identifier masking inside report CONTENT is decided when a report is generated (Phase 5,
D3-10): masked or report-scope pseudonymised unless ``cdr.d3.identifier.unmask`` is allowed.
Formula neutralisation for spreadsheets is likewise a generation-time requirement.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from enum import StrEnum

from fastapi.responses import StreamingResponse

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.models.file_object import FilePurpose
from app.cdr.outbox.delivery import validate_note
from app.cdr.schemas.common import ErrorDetail
from app.cdr.security.context import SecurityContext
from app.cdr.security.dependencies import forbidden
from app.cdr.security.operations import ProtectedOperation
from app.cdr.security.protected_files import _release
from app.cdr.security.resources import stored_file
from app.cdr.storage.file_store import FileStore


class ExportFormat(StrEnum):
    PDF = "pdf"
    XLSX = "xlsx"
    XLS = "xls"
    CSV = "csv"


# Media types the report generator records for each exportable format (exact match only).
EXPORT_MEDIA_TYPES: dict[ExportFormat, str] = {
    ExportFormat.PDF: "application/pdf",
    ExportFormat.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def stored_export_format(purpose: str | None, media_type: str | None) -> ExportFormat | None:
    """The export format of a stored file, or ``None`` if it cannot be trusted or is unknown.

    Only ``report`` files qualify: their media type is written by the server (the report
    generator), never taken from a client upload.
    """
    if purpose != FilePurpose.REPORT.value or not isinstance(media_type, str):
        return None
    for fmt, known in EXPORT_MEDIA_TYPES.items():
        if media_type == known:
            return fmt
    return None


@dataclass(frozen=True)
class ExportRequest:
    file_id: uuid.UUID
    format: ExportFormat
    justification: str

    @classmethod
    def parse(cls, file_id: uuid.UUID, format: object, justification: object) -> ExportRequest:
        try:
            fmt = ExportFormat(str(format))
        except ValueError:
            raise _invalid("format", "unsupported export format") from None
        try:
            text = validate_note(justification if isinstance(justification, str) else "")
        except ValueError as exc:
            raise _invalid("justification", str(exc)) from None
        return cls(file_id, fmt, text)


def _invalid(field: str, issue: str) -> ApiError:
    return ApiError(
        400,
        ErrorCode.VALIDATION_ERROR,
        "The request is invalid.",
        [ErrorDetail(field=field, issue=issue)],
    )


def authorized_export(
    ctx: SecurityContext, store: FileStore, export: ExportRequest, *, download_name: str | None = None
) -> StreamingResponse:
    # Only a route declared with ``protect(cdr.d3.report.export, ..., export=True)`` may
    # export; the route guard checks the tag at start-up, this check holds at run time.
    if not ctx.export_route or not isinstance(export, ExportRequest):
        raise forbidden()
    # Check the stored type before anything is opened or recorded. The stored-case decision
    # is checked first so callers without it learn nothing about the stored file.
    info = stored_file(store, export.file_id)
    if not ctx.allowed(ProtectedOperation.REPORT_EXPORT, info.case_id):
        raise forbidden()
    stored_format = stored_export_format(info.purpose, info.declared_media_type)
    if stored_format is None:
        raise ApiError(409, ErrorCode.CONFLICT, "The file is not available for export.")
    if stored_format is not export.format:
        raise _invalid("format", "format does not match the stored report")
    return _release(
        ctx,
        store,
        export.file_id,
        ProtectedOperation.REPORT_EXPORT,
        download_name=download_name or f"{export.file_id}.{export.format.value}",
        details={"format": export.format.value, "justification": export.justification},
    )
