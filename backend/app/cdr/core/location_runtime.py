"""Application runtime services for the D3 feature routes (Phase 1).

Built lazily on first use from ``Settings`` (database, encrypted file store, Step 5 intake,
Step 8 integration gateway, D3-01 import service). Anything missing or unavailable fails
closed: the route answers 503 ``UPSTREAM_UNAVAILABLE`` and nothing is guessed. Tests may
inject a fully built ``AppRuntime`` (``app.state.runtime``).
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session, sessionmaker

from app.cdr.api.errors import ApiError, ErrorCode
from app.cdr.core.location_config import Settings

logger = logging.getLogger("d3.runtime")


@dataclass
class AppRuntime:
    settings: Settings
    sessions: sessionmaker[Session]
    store: Any  # FileStore
    intake: Any  # UploadIntake
    gateway: Any  # IntegrationGateway
    tower_import: Any  # TowerImportService


class RuntimeProvider:
    """Builds the runtime once; a failure is retried on the next request (never cached)."""

    def __init__(self, settings: Settings, runtime: AppRuntime | None = None) -> None:
        self._settings = settings
        self._runtime = runtime
        self._lock = threading.Lock()

    def get(self) -> AppRuntime:
        with self._lock:
            if self._runtime is None:
                self._runtime = _build(self._settings)
            return self._runtime


def _build(settings: Settings) -> AppRuntime:
    from app.cdr.db.location_session import engine_from_settings, make_session_factory
    from app.cdr.intake.policy import policy_from_settings
    from app.cdr.intake.service import UploadIntake
    from app.cdr.integrations.gateway import IntegrationGateway
    from app.cdr.integrations.loader import load_adapter
    from app.cdr.services.tower_import import TowerImportService
    from app.cdr.storage.file_store import build_file_store

    sessions = make_session_factory(engine_from_settings(settings))
    key_provider = load_adapter("key_provider", settings)
    store = build_file_store(settings, sessions, key_provider)
    intake = UploadIntake(
        store, load_adapter("malware_scanner", settings), policy_from_settings(settings)
    )
    gateway = IntegrationGateway(settings, key_provider=key_provider)
    return AppRuntime(
        settings=settings,
        sessions=sessions,
        store=store,
        intake=intake,
        gateway=gateway,
        tower_import=TowerImportService(store, intake),
    )


def runtime_of(request: Request) -> AppRuntime:
    provider = getattr(request.app.state, "runtime", None)
    if not isinstance(provider, RuntimeProvider):
        raise ApiError(503, ErrorCode.UPSTREAM_UNAVAILABLE, "A required service is unavailable.")
    try:
        return provider.get()
    except Exception as exc:  # noqa: BLE001 - any configuration/adapter problem fails closed
        logger.warning("runtime unavailable (%s)", type(exc).__name__)
        raise ApiError(
            503, ErrorCode.UPSTREAM_UNAVAILABLE, "A required service is unavailable."
        ) from None
