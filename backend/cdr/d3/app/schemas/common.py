"""Common API schemas (approved API conventions, v2 section 6)."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    field: str | None = None
    issue: str


class ErrorBody(BaseModel):
    code: str
    message: str
    details: list[ErrorDetail] = Field(default_factory=list)
    request_id: str | None = None


class ErrorResponse(BaseModel):
    error: ErrorBody


class PageInfo(BaseModel):
    limit: int
    next_cursor: str | None = None


class Meta(BaseModel):
    case_id: str | None = None
    generated_at: datetime
    location_precision: str | None = None
    notice: str | None = None
    disclaimer: str | None = None


class Envelope[T](BaseModel):
    data: T
    page: PageInfo | None = None
    meta: Meta | None = None
