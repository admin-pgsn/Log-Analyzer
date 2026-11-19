"""IPDR overview dashboard endpoint (SEC-D2).

* ``POST /api/v1/overview``: aggregates for one window (``app.analytics.overview``). Needs ``data.read_masked`` and an
  open case like every data endpoint; audited (``overview.view``) with the window and a digest of the answer. The
  answer holds counts only (no subscriber identifier), so it is the same masked or unmasked.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.exc import OperationalError

from app.ipdr.analytics.overview import overview
from app.ipdr.analytics.search import SearchError, set_timeout
from app.ipdr.api.deps import client_ip, open_case, require
from app.ipdr.security import audit
from app.ipdr.security.accounts import Principal
from app.ipdr.security.masking import policy_for
from app.ipdr.security.permissions import DATA_READ_MASKED

router = APIRouter(prefix="/api/v1", tags=["overview"])


class OverviewRequest(BaseModel):
    case_ref: str = Field(min_length=3, max_length=128)
    time_from: datetime
    time_to: datetime


@router.post("/overview")
def overview_view(body: OverviewRequest, request: Request, p: Principal = Depends(require(DATA_READ_MASKED))):
    s = request.app.state.settings
    with request.app.state.engine.begin() as conn:
        open_case(conn, body.case_ref, p)
        policy = policy_for(conn, p, body.case_ref, approval_required=s.UNMASK_REQUIRES_APPROVAL,
                            masking=s.MASKING_ENABLED)
        set_timeout(conn, s.SEARCH_TIMEOUT_S)
        try:
            out = overview(conn, body.time_from, body.time_to, max_days=s.SEARCH_MAX_DAYS)
        except SearchError as exc:
            raise HTTPException(422, str(exc)) from None
        except OperationalError as exc:
            if getattr(exc.orig, "sqlstate", None) == "57014":
                raise HTTPException(503, f"query exceeded {s.SEARCH_TIMEOUT_S} s; narrow the time range") from None
            raise
        set_timeout(conn, 0)
        digest = hashlib.sha256(json.dumps(out, sort_keys=True, default=str).encode()).hexdigest()
        audit.append(conn, p.actor, "overview.view", target_type="search", target_ref=digest[:16], case_ref=body.case_ref,
                     client_ip=client_ip(request),
                     details={"window": out["window"], "result_sha256": digest, "total_flows": out["total_flows"],
                              "unmasked": policy.unmasked})
    return {"case_ref": body.case_ref, "masked": not policy.unmasked, "masking_reason": policy.reason, **out}
