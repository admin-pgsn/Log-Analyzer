"""Analyst labels: mark a number of a case as suspect / associate / person of interest, or clear the label.

Labels are the analyst's own designation and are stored as append-only events (history is kept). Every change is
audited in the same transaction. Access follows the case scope used by every other endpoint.
"""

from typing import Literal

from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, Field

from app.cdr.db.connections import get_db
from app.cdr.security.analyst_auth import CaseScope, case_scope
from app.cdr.services import audit_service, label_service
from app.cdr.services.audit_service import AuditActions

router = APIRouter(prefix="/labels", tags=["Analyst labels"])


class LabelBody(BaseModel):
    number: str = Field(..., min_length=1, max_length=40, description="Phone number (canonical under the active MSISDN rule)")
    label: Literal["suspect", "associate", "person_of_interest"]
    note: str | None = Field(None, max_length=500)


class LabelView(BaseModel):
    number: str
    label: str | None
    note: str | None = None
    set_by: str
    set_at: str | None = None


class LabelList(BaseModel):
    case_id: str
    labels: list[dict]


class LabelHistory(BaseModel):
    case_id: str
    number: str
    events: list[dict]


@router.get("", response_model=LabelList, summary="Current analyst labels of a case")
def list_labels(
    request: Request,
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    labels = label_service.list_labels(conn, scope.case_id)
    audit_service.record(conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.LABEL_VIEW,
                         resource=request.url.path, result_count=len(labels))
    return {"case_id": scope.case_id, "labels": labels}


@router.put("", summary="Set the label of a number (suspect / associate / person_of_interest)")
def set_label(
    request: Request,
    body: LabelBody,
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    done = label_service.change_label(conn, scope.analyst, case_id=scope.case_id, number=body.number,
                                      label=body.label, note=body.note, resource=request.url.path)
    return {"case_id": scope.case_id, **done}


@router.delete("", summary="Clear the label of a number (the history is kept)")
def clear_label(
    request: Request,
    number: str = Query(..., min_length=1, max_length=40),
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    done = label_service.change_label(conn, scope.analyst, case_id=scope.case_id, number=number, label=None,
                                      note=None, resource=request.url.path)
    return {"case_id": scope.case_id, **done}


@router.get("/history", response_model=LabelHistory, summary="All label changes of one number, newest first")
def label_history(
    request: Request,
    number: str = Query(..., min_length=1, max_length=40),
    limit: int = Query(50, ge=1, le=200),
    scope: CaseScope = Depends(case_scope),
    conn=Depends(get_db),
):
    events = label_service.label_history(conn, scope.case_id, number, limit)
    audit_service.record(conn, scope.analyst, case_id=scope.case_id, action_type=AuditActions.LABEL_VIEW,
                         resource=request.url.path, parameters={"number": number}, result_count=len(events))
    return {"case_id": scope.case_id, "number": events[0]["number"] if events else number, "events": events}
