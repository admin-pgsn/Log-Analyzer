"""Case creation for the Case Association selector (provisional D1 registry, docs/10 #22)."""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.cdr.db.session import get_db
from app.cdr.security.auth import CurrentPrincipal
from app.cdr.services.case_service import CaseError, create_case

router = APIRouter(tags=["cases"], responses={401: {"description": "Missing or invalid bearer token"}})


class CaseCreateRequest(BaseModel):
    case_id: str = Field(description="Case identifier: non-empty, no surrounding spaces, ≤ 200 characters, "
                                     "no control characters (docs/10 #37)")


class CaseResponse(BaseModel):
    case_id: str
    created_by: str
    created_at: datetime


@router.post("/cases", response_model=CaseResponse, status_code=201,
             summary="Create a case and grant the caller access to it",
             responses={409: {"description": "Case ID already exists (letter case ignored)"},
                        422: {"description": "Invalid case ID"}})
def create_case_endpoint(
    body: CaseCreateRequest,
    principal: CurrentPrincipal,
    session: Annotated[Session, Depends(get_db)],
) -> CaseResponse:
    """The case is stored permanently; the caller can select it at once (it appears in
    `GET /auth/me` → `case_ids`). Other users need it in their token or a database grant."""
    try:
        case = create_case(session, body.case_id, principal)
    except CaseError as exc:
        raise HTTPException(exc.status_code, detail={"code": exc.code, "message": exc.message}) from exc
    return CaseResponse(case_id=case.case_id, created_by=case.created_by, created_at=case.created_at)
