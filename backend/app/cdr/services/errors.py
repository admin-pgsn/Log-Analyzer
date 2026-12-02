"""Exceptions shared by the D3 feature services (mapped to API errors in ``app.cdr.api.envelope``)."""

from __future__ import annotations


class ServiceDenied(PermissionError):
    """Missing ALLOW decision, separation of duties, or no effective human identity (-> 403)."""


class ServiceRefused(ValueError):
    """The request is not acceptable in the current state. Carries a fixed code only."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code
