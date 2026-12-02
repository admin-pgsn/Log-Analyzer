"""D3-13 evidence verification response schemas (Phase 1, development).

Response models validate what leaves the API: a field that is not declared here is dropped
(no storage path, key or internal identifier can be added to a response by accident).
"""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from app.cdr.schemas.common import Meta

SHA256 = r"^[0-9a-fA-F]{64}$"
ISO_TIMESTAMP = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}"


class EvidenceVerification(BaseModel):
    """One recorded ``evidence.verified`` custody event of case evidence."""

    model_config = ConfigDict(extra="ignore")

    verification_id: uuid.UUID
    # Kept as the recorded ISO-8601 string (identical to the history endpoint's value).
    verified_at: str = Field(pattern=ISO_TIMESTAMP)
    verified_by: str
    case_id: str
    evidence_ref: str
    evidence_ref_type: Literal["file", "evidence"]
    evidence_kind: str
    result: Literal["pass", "fail", "unavailable"]
    reason: str | None = None
    expected_sha256: str | None = Field(default=None, pattern=SHA256)
    observed_sha256: str | None = Field(default=None, pattern=SHA256)
    size_bytes: int = Field(ge=0)
    method: str | None = None  # null: no file was read (status not eligible)
    principal_kind: str | None = None
    on_behalf_of: str | None = None
    request_id: str | None = None


class EvidenceVerificationResponse(BaseModel):
    data: EvidenceVerification
    meta: Meta
