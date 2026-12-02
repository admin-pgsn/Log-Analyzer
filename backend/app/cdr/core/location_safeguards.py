"""Production safeguards.

The application refuses to start in production when any of the following is true:

* a DEV-ONLY adapter is selected for any port;
* debug mode is enabled;
* the DEV-ONLY keyring file setting is present;
* a DEV-ONLY event store setting is present (Step 6);
* the DEV-ONLY package ``dev_only`` is importable (it must not exist in the production image).
"""

from __future__ import annotations

import importlib.util

from app.cdr.core.location_config import ADAPTER_REGISTRY, AdapterStatus, Settings

# The SAMPLE adapters used to be a package that the production image did not contain. They are part of this package now, so this
# check always finds them: the location & reports part cannot run in production mode until real adapters replace them (none exist).
DEV_ONLY_PACKAGE = "app.cdr.integrations.sample_adapters"


class ProductionSafetyError(RuntimeError):
    """Raised when the configuration is not safe to run in production."""

    def __init__(self, violations: list[str]):
        self.violations = violations
        super().__init__("Refusing to start in production: " + "; ".join(violations))


def dev_only_importable() -> bool:
    """True when the DEV-ONLY package can be imported in this runtime."""
    return importlib.util.find_spec(DEV_ONLY_PACKAGE) is not None


def find_production_violations(settings: Settings) -> list[str]:
    if not settings.is_production:
        return []

    violations: list[str] = []
    for port, key in settings.adapter_selection().items():
        status, _contract = ADAPTER_REGISTRY[port][key]
        if status is AdapterStatus.DEV_ONLY:
            violations.append(f"{port}={key} is a DEV-ONLY adapter")
    if settings.debug:
        violations.append("debug must be disabled")
    if settings.dev_keyring_file:
        violations.append("dev_keyring_file (DEV-ONLY keyring) must not be set")
    if settings.dev_event_store_file or settings.dev_event_store_offline:
        violations.append("dev_event_store_* (DEV-ONLY event store) must not be set")
    if dev_only_importable():
        violations.append(f"DEV-ONLY package '{DEV_ONLY_PACKAGE}' is importable")
    return violations


def enforce_production_safeguards(settings: Settings) -> None:
    violations = find_production_violations(settings)
    if violations:
        raise ProductionSafetyError(violations)
