"""Strict request model base (Step 7, plan Stage 7.7).

Every request body model of a D3 endpoint must inherit ``StrictRequest`` (enforced by a
test): unknown fields are rejected and strings are bounded. Validation errors use the
standard envelope and never echo submitted values (Step 1 rule).
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

MAX_STRING_CHARS = 2000


class StrictRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", str_max_length=MAX_STRING_CHARS, frozen=True)
