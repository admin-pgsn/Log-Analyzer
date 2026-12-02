"""Access to the three security ports with fail-closed behaviour (Step 7, Stage 7.3).

* Adapters are loaded lazily through the adapter loader. A missing adapter (production
  contract still PROPOSED, decision D-08) or a refused DEV-ONLY adapter becomes
  ``SecurityUnavailable`` -> HTTP 503, never an allow.
* Every port call runs with ``D3_SECURITY_CALL_TIMEOUT_SECONDS``; a timeout becomes
  ``SecurityTimeout``; any unexpected exception becomes ``SecurityUnavailable``.
* A port that returns the wrong type is treated as unavailable (never as allowed).
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from typing import Any

from app.cdr.core.location_config import Settings
from app.cdr.integrations.ports import (
    SecurityPortError,
    SecurityTimeout,
    SecurityUnavailable,
)
from app.cdr.security.context import (
    AuthorizationDecision,
    AuthorizationRequest,
    CaseAccessDecision,
    CaseAccessRequest,
    Principal,
    RequestCredentials,
)

logger = logging.getLogger("d3.security")

PORTS = ("identity_provider", "authorization_service", "case_access")


def call_security_port[T](fn: Callable[..., T], timeout: float, *args: Any, **kwargs: Any) -> T:
    """Run a port call with a time limit. Never returns on error; errors are fail-closed."""
    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="d3-security-call")
    try:
        future = executor.submit(fn, *args, **kwargs, timeout_seconds=timeout)
        try:
            return future.result(timeout=timeout)
        except FutureTimeout:
            raise SecurityTimeout(f"no answer within {timeout:g} s") from None
        except SecurityPortError:
            raise
        except Exception as exc:  # noqa: BLE001 - any adapter fault means "cannot decide"
            logger.warning("security port error (%s)", type(exc).__name__)
            raise SecurityUnavailable(f"unexpected error ({type(exc).__name__})") from None
    finally:
        executor.shutdown(wait=False, cancel_futures=True)


class SecurityServices:
    """Holds the identity, authorization and case-access adapters for one application."""

    def __init__(
        self,
        settings: Settings,
        *,
        identity: Any = None,
        authorization: Any = None,
        case_access: Any = None,
        auditor: Any = None,
    ) -> None:
        self.settings = settings
        self._adapters: dict[str, Any] = {
            "identity_provider": identity,
            "authorization_service": authorization,
            "case_access": case_access,
        }
        self._lock = threading.Lock()
        self.auditor = auditor  # set by Stage 7.8 (security audit events)

    @property
    def timeout(self) -> float:
        return self.settings.security_call_timeout_seconds

    def _adapter(self, port: str) -> Any:
        with self._lock:
            adapter = self._adapters[port]
            if adapter is not None:
                return adapter
            from app.cdr.integrations.loader import load_adapter

            try:
                adapter = load_adapter(port, self.settings)
            except Exception as exc:  # noqa: BLE001 - unavailable adapter means deny
                logger.warning("security adapter %s unavailable (%s)", port, type(exc).__name__)
                raise SecurityUnavailable(f"{port} adapter not available") from None
            self._adapters[port] = adapter
            return adapter

    def authenticate(self, credentials: RequestCredentials) -> Principal:
        principal = call_security_port(
            self._adapter("identity_provider").authenticate, self.timeout, credentials
        )
        if not isinstance(principal, Principal):
            raise SecurityUnavailable("identity provider returned no principal")
        return principal

    def decide(self, request: AuthorizationRequest) -> AuthorizationDecision | None:
        decision = call_security_port(
            self._adapter("authorization_service").decide, self.timeout, request
        )
        return decision if isinstance(decision, AuthorizationDecision) else None

    def check_case(self, request: CaseAccessRequest) -> CaseAccessDecision | None:
        decision = call_security_port(
            self._adapter("case_access").check_case, self.timeout, request
        )
        return decision if isinstance(decision, CaseAccessDecision) else None
