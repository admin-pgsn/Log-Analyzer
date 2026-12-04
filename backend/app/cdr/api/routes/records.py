"""D3-10 reports, D3-11 audit trail, D3-12 chain of custody, D3-13 evidence verification.

Downloads only through the Step 7 release paths: ``verified_release`` (read, custody event
``evidence.accessed``) and ``authorized_export`` (export route tag, justification, custody
event ``report.exported``). The DR-07 evidence route resolves the case from the STORED file
record (never from the request) and hides existence (404) without case access.

D3-13: performing a verification needs ``cdr.d3.evidence.verify`` (case action ``verify``);
reading recorded verifications (history, ``GET /evidence/verifications/{verification_id}``)
needs ``cdr.d3.evidence.read`` (case action ``view``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Path, Query, Request
from pydantic import Field

from app.cdr.api.envelope import map_service_errors, ok
from app.cdr.api.routes.locations import EntityIn, Period, _entities, _optional
from app.cdr.outbox.delivery import NOTE_MAX_CHARS, NOTE_MIN_CHARS
from app.cdr.core.location_runtime import AppRuntime, runtime_of
from app.cdr.schemas.base import StrictRequest
from app.cdr.schemas.evidence import EvidenceVerificationResponse
from app.cdr.security.context import CaseAction, ResourceRef, ResourceType, SecurityContext
from app.cdr.security.dependencies import case_from_path, enforce, protect, services_of
from app.cdr.security.export_policy import ExportRequest, authorized_export
from app.cdr.security.operations import ProtectedOperation as Op
from app.cdr.security.protected_files import verified_release
from app.cdr.services.events import EventViewService
from app.cdr.services.evidence import EvidenceService
from app.cdr.services.provenance import ProvenanceService
from app.cdr.services.reports import ReportService

router = APIRouter(tags=["records"])
CASE = case_from_path("case_id")
EVENT_TYPE = r"^[a-z][a-z0-9_.]{1,63}$"
REF = r"^[A-Za-z0-9._:-]{1,128}$"


class ReportRequest(Period):
    format: Literal["pdf", "xlsx"]
    entities: list[EntityIn] = Field(min_length=1, max_length=10)
    window_seconds: int | None = Field(default=None, ge=1, le=86_400)
    title: str | None = Field(default=None, max_length=200)


class ExportBody(StrictRequest):
    format: Literal["pdf", "xlsx"]
    # Same bounds as ``validate_note``, which ExportRequest.parse applies again after stripping
    # whitespace (whitespace-only, control characters and identifier-like digit runs refused).
    justification: str = Field(min_length=NOTE_MIN_CHARS, max_length=NOTE_MAX_CHARS)


def _optional_trail(request: Request, ctx: SecurityContext, case_id: str) -> None:
    """Ask (but do not require) the audit-read and custody-read decisions: when the caller may read them, the report
    carries the audit trail and the chain of custody; when not, the report says it does not."""
    from app.cdr.security.dependencies import SecurityApiError

    for operation in (Op.AUDIT_READ, Op.CUSTODY_READ):
        try:
            enforce(services_of(request), ctx, operation, ResourceRef.case(case_id), case_action=CaseAction.VIEW)
        except SecurityApiError:
            pass  # the report then states that the trail was not included


# ------------------------------------------------------------------ D3-10 reports
@router.post("/cases/{case_id}/reports", status_code=201)
def create_report(
    case_id: str,
    body: ReportRequest,
    request: Request,
    ctx: SecurityContext = protect(Op.REPORT_CREATE, resource=CASE, case_action=CaseAction.ANALYSE),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    _optional(request, ctx, case_id)
    _optional_trail(request, ctx, case_id)  # audit trail + chain of custody for the report, best effort
    data = map_service_errors(
        lambda: ReportService(runtime).create(
            ctx,
            case_id,
            fmt=body.format,
            entities=_entities(body.entities),
            time_from=body.time_from,
            time_to=body.time_to,
            window_seconds=body.window_seconds,
            title=body.title,
        )
    )
    return ok(data, case_id=case_id, disclaimer=data["disclaimer"])


@router.get("/cases/{case_id}/reports")
def list_reports(
    case_id: str,
    ctx: SecurityContext = protect(Op.REPORT_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        map_service_errors(lambda: ReportService(runtime).list(ctx, case_id)), case_id=case_id
    )


@router.get("/cases/{case_id}/reports/{report_id}/content")
def report_content(
    case_id: str,
    report_id: uuid.UUID,
    ctx: SecurityContext = protect(Op.REPORT_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
):
    row = map_service_errors(lambda: ReportService(runtime).report_of_case(case_id, report_id))
    return verified_release(
        ctx, runtime.store, report_id, Op.REPORT_READ, download_name=ReportService(runtime).download_name(row)
    )


@router.post("/cases/{case_id}/reports/{report_id}/export")
def export_report(
    case_id: str,
    report_id: uuid.UUID,
    body: ExportBody,
    ctx: SecurityContext = protect(
        Op.REPORT_EXPORT, resource=CASE, case_action=CaseAction.EXPORT, export=True
    ),
    runtime: AppRuntime = Depends(runtime_of),
):
    row = map_service_errors(lambda: ReportService(runtime).report_of_case(case_id, report_id))
    return authorized_export(
        ctx, runtime.store, ExportRequest.parse(report_id, body.format, body.justification),
        download_name=ReportService(runtime).download_name(row),
    )


# ------------------------------------------------------------------ D3-11 audit
@router.get("/cases/{case_id}/audit")
def audit_trail(
    case_id: str,
    time_from: Annotated[datetime | None, Query()] = None,
    time_to: Annotated[datetime | None, Query()] = None,
    event_type: Annotated[str | None, Query(pattern=EVENT_TYPE)] = None,
    target_type: Annotated[str | None, Query(pattern=r"^[a-z][a-z0-9_]{0,63}$")] = None,
    target_id: Annotated[str | None, Query(pattern=REF)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    cursor: Annotated[str | None, Query(max_length=2000)] = None,
    ctx: SecurityContext = protect(Op.AUDIT_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    items, next_cursor = map_service_errors(
        lambda: EventViewService(runtime).audit(
            ctx,
            case_id,
            time_from=time_from,
            time_to=time_to,
            event_type=event_type,
            target_type=target_type,
            target_id=target_id,
            limit=limit,
            cursor=cursor,
        )
    )
    return ok(
        items,
        case_id=case_id,
        limit=limit,
        next_cursor=next_cursor,
        notice="Read-only view of the shared audit store (C-05 PROPOSED).",
    )


# ------------------------------------------------------------------ D3-12 custody
@router.get("/cases/{case_id}/custody")
def custody_chain(
    case_id: str,
    evidence_ref: Annotated[str | None, Query(pattern=REF)] = None,
    time_from: Annotated[datetime | None, Query()] = None,
    time_to: Annotated[datetime | None, Query()] = None,
    event_type: Annotated[str | None, Query(pattern=EVENT_TYPE)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
    cursor: Annotated[str | None, Query(max_length=2000)] = None,
    ctx: SecurityContext = protect(Op.CUSTODY_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    items, next_cursor, completeness = map_service_errors(
        lambda: EventViewService(runtime).custody(
            ctx,
            case_id,
            evidence_ref=evidence_ref,
            time_from=time_from,
            time_to=time_to,
            event_type=event_type,
            limit=limit,
            cursor=cursor,
        )
    )
    return ok(
        items,
        case_id=case_id,
        limit=limit,
        next_cursor=next_cursor,
        extra_meta={"completeness": completeness},
    )


@router.get("/cases/{case_id}/records/{record_id}/custody")
def record_custody(
    case_id: str,
    record_id: Annotated[str, Path(pattern=r"^[0-9A-Fa-f-]{36}$")],
    ctx: SecurityContext = protect(Op.CUSTODY_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    """C-06: source file, row, record reference, custody events and verification status."""
    data = map_service_errors(
        lambda: ProvenanceService(runtime).custody_trace(ctx, case_id, record_id)
    )
    return ok(
        data,
        case_id=case_id,
        notice="Read-only view of Developer 1 custody events (C-06 PROPOSED); nothing is reconstructed.",
    )


# ------------------------------------------------------------------ D3-13 evidence verification
def _stored_case(request: Request) -> ResourceRef:
    """DR-07: the case comes from the STORED file record (404 if unknown or without case)."""
    from app.cdr.api.errors import ApiError, ErrorCode

    try:
        file_id = uuid.UUID(str(request.path_params.get("evidence_id", "")))
    except ValueError:
        raise ApiError(404, ErrorCode.NOT_FOUND, "The requested resource was not found.") from None
    case_id = EvidenceService(runtime_of(request)).case_of_file(file_id)
    if case_id is None:
        raise ApiError(404, ErrorCode.NOT_FOUND, "The requested resource was not found.")
    return ResourceRef(ResourceType.EVIDENCE, str(file_id), case_id)


def _verification_case(request: Request) -> ResourceRef:
    """The case of a recorded verification comes from the STORED custody event (404 if none).

    Only case-bound verifications are served here; tower source file verifications are not
    case data and are read via ``/towers/imports/{batch_id}/source-verifications``.
    """
    from app.cdr.api.errors import ApiError, ErrorCode
    from app.cdr.security.context import SecurityTypeError

    not_found = ApiError(404, ErrorCode.NOT_FOUND, "The requested resource was not found.")
    try:
        verification_id = uuid.UUID(str(request.path_params.get("verification_id", "")))
    except ValueError:
        raise not_found from None
    found = EvidenceService(runtime_of(request)).case_of_verification(verification_id)
    if found is None:
        raise not_found
    case_id, evidence_ref = found
    try:
        return ResourceRef(ResourceType.EVIDENCE, evidence_ref, case_id)
    except SecurityTypeError:
        raise not_found from None


@router.get(
    "/evidence/verifications/{verification_id}", response_model=EvidenceVerificationResponse
)
def get_evidence_verification(
    verification_id: uuid.UUID,
    ctx: SecurityContext = protect(
        Op.EVIDENCE_READ,
        resource=_verification_case,
        case_action=CaseAction.VIEW,
        hide_existence=True,
    ),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    """One recorded verification of case evidence (read-only; ``cdr.d3.evidence.read``)."""
    data = map_service_errors(
        lambda: EvidenceService(runtime).get_verification(ctx, verification_id)
    )
    return ok(data, case_id=data["case_id"])


@router.post("/evidence/{evidence_id}/verifications", status_code=201)
def verify_stored_evidence(
    evidence_id: uuid.UUID,
    ctx: SecurityContext = protect(
        Op.EVIDENCE_VERIFY,
        resource=_stored_case,
        case_action=CaseAction.VERIFY,
        hide_existence=True,
    ),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(lambda: EvidenceService(runtime).verify_file(ctx, evidence_id))
    return ok(data)


@router.get("/evidence/{evidence_id}/verifications")
def stored_evidence_history(
    evidence_id: uuid.UUID,
    request: Request,
    ctx: SecurityContext = protect(
        Op.EVIDENCE_READ,
        resource=_stored_case,
        case_action=CaseAction.VIEW,
        hide_existence=True,
    ),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    case_id = _stored_case(request).case_id
    return ok(
        map_service_errors(
            lambda: EvidenceService(runtime).history(ctx, case_id, str(evidence_id))
        ),
        case_id=case_id,
    )


@router.post("/cases/{case_id}/source-evidence/{evidence_id}/verifications", status_code=201)
def verify_source_evidence(
    case_id: str,
    evidence_id: Annotated[str, Field(pattern=REF)],
    ctx: SecurityContext = protect(
        Op.EVIDENCE_VERIFY, resource=CASE, case_action=CaseAction.VERIFY
    ),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    data = map_service_errors(
        lambda: EvidenceService(runtime).verify_source(ctx, case_id, evidence_id)
    )
    return ok(data, case_id=case_id)


@router.get("/cases/{case_id}/source-evidence/{evidence_id}/verifications")
def source_evidence_history(
    case_id: str,
    evidence_id: Annotated[str, Field(pattern=REF)],
    ctx: SecurityContext = protect(Op.EVIDENCE_READ, resource=CASE, case_action=CaseAction.VIEW),
    runtime: AppRuntime = Depends(runtime_of),
) -> dict:
    return ok(
        map_service_errors(lambda: EvidenceService(runtime).history(ctx, case_id, evidence_id)),
        case_id=case_id,
    )
