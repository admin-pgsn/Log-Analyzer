"""CDR-HOST: minimal copies of two D3 test helpers that serve_d3.py used.

* ``make_settings``  - verbatim copy of ``tests/helpers.py::make_settings`` (D3 test code)
* ``make_policy``    - verbatim copy of ``tests/integration/test_upload_intake.py::make_policy`` (D3 test code)
"""

from __future__ import annotations

from app.cdr.core.location_config import ADAPTER_REGISTRY, AdapterStatus, Settings
from app.cdr.intake.policy import (
    CSV_DECLARED,
    CSV_MEDIA_TYPE,
    XLSX_DECLARED,
    XLSX_MEDIA_TYPE,
    FileTypeRule,
    UploadPolicy,
)

DEV_ADAPTERS: dict[str, str] = {
    port: next(key for key, (status, _) in adapters.items() if status is AdapterStatus.DEV_ONLY)
    for port, adapters in ADAPTER_REGISTRY.items()
}


def make_settings(
    environment: str = "test", use_dev_adapters: bool = True, **overrides
) -> Settings:
    values: dict = {"environment": environment}
    if use_dev_adapters:
        values.update(DEV_ADAPTERS)
    values.update(overrides)
    return Settings(**values)


def make_policy(timeout: float = 0.5, csv_max: int = 200_000) -> UploadPolicy:
    return UploadPolicy(
        rules={
            "csv": FileTypeRule("csv", "csv", csv_max, CSV_MEDIA_TYPE, frozenset(CSV_DECLARED)),
            "xlsx": FileTypeRule(
                "xlsx", "xlsx", 200_000, XLSX_MEDIA_TYPE, frozenset(XLSX_DECLARED)
            ),
        },
        scan_timeout_seconds=timeout,
    )
