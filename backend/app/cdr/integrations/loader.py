"""Adapter loader.

* PROPOSED (production) adapters: not implemented until their integration contract is FINAL;
  selecting one raises ``AdapterNotAvailable`` with the contract reference.
* DEV-ONLY adapters: imported dynamically by string path (``app/`` never imports ``dev_only``
  statically) and refused outright in production, as a second line of defence after
  ``app.cdr.core.location_safeguards``.
"""

from __future__ import annotations

import importlib
from typing import Any

from app.cdr.core.location_config import ADAPTER_REGISTRY, AdapterStatus, Settings

# (port, adapter key) -> "module:factory". Factories take the Settings object.
DEV_ONLY_FACTORIES: dict[tuple[str, str], str] = {
    ("key_provider", "dev_local"): "app.cdr.integrations.sample_adapters.keys:build_local_key_provider",
    ("malware_scanner", "dev_marker"): "app.cdr.integrations.sample_adapters.scanner:build_marker_scanner",
    ("audit_store", "dev_stub"): "app.cdr.integrations.sample_adapters.event_store:build_audit_store",
    ("custody_store", "dev_stub"): "app.cdr.integrations.sample_adapters.event_store:build_custody_store",
    # Step 7 (Stage 7.2): DEV-ONLY SAMPLE security adapters
    ("identity_provider", "dev_stub"): "app.cdr.integrations.sample_adapters.identity:build_sample_identity_provider",
    ("authorization_service", "dev_policy"): (
        "app.cdr.integrations.sample_adapters.policy:build_sample_authorization_service"
    ),
    ("case_access", "dev_sample"): "app.cdr.integrations.sample_adapters.policy:build_sample_case_access_service",
    # Step 8: DEV-ONLY SAMPLE data adapters (synthetic SAMPLE-D3-v1 fixtures)
    ("cdr_record_source", "dev_sample"): "app.cdr.integrations.sample_adapters.cdr_source:build_sample_cdr_source",
    ("evidence_source", "dev_sample"): (
        "app.cdr.integrations.sample_adapters.evidence_source:build_sample_evidence_source"
    ),
    ("finding_source", "dev_sample"): (
        "app.cdr.integrations.sample_adapters.finding_source:build_sample_finding_source"
    ),
    ("audit_query", "dev_sample"): "app.cdr.integrations.sample_adapters.event_query:build_sample_audit_query",
    ("custody_query", "dev_sample"): "app.cdr.integrations.sample_adapters.event_query:build_sample_custody_query",
    ("notifier", "dev_log"): "app.cdr.integrations.sample_adapters.notifier:build_sample_notifier",
}


class AdapterNotAvailable(RuntimeError):
    pass


def load_adapter(port: str, settings: Settings) -> Any:
    if port not in ADAPTER_REGISTRY:
        raise AdapterNotAvailable(f"Unknown port {port!r}")
    key = settings.adapter_selection()[port]
    status, contract = ADAPTER_REGISTRY[port][key]

    if (port, key) == ("cdr_record_source", "dev1_db_view") and settings.d1_view_enabled:
        # S5-C: explicit opt-in only; the default (not enabled) falls through to the refusal.
        from app.cdr.integrations.adapters.d1_cdr_view import build_d1_cdr_view_source
        from app.cdr.integrations.adapters.d1_pg_provider import build_postgres_d1_row_provider

        if settings.d1_database_url is None:  # Settings validation prevents this
            raise AdapterNotAvailable("cdr_record_source=dev1_db_view: d1_database_url is not set")
        return build_d1_cdr_view_source(build_postgres_d1_row_provider(settings.d1_database_url))

    if (port, key) == ("audit_query", "shared_audit_query_api") and settings.audit_read_enabled:
        # S6-B (C-05): explicit opt-in only; the default (not enabled) falls through to the refusal.
        from app.cdr.integrations.adapters.shared_audit_reader import build_shared_audit_query

        if settings.audit_database_url is None:  # Settings validation prevents this
            raise AdapterNotAvailable("audit_query=shared_audit_query_api: audit_database_url is not set")
        return build_shared_audit_query(settings.audit_database_url)

    if (port, key) in (
        ("custody_query", "dev1_custody_view"),
        ("evidence_source", "dev1_db_view"),
    ) and settings.custody_read_enabled:
        # C-06: explicit opt-in only; the default (not enabled) falls through to the refusal.
        from app.cdr.integrations.adapters.d1_custody_reader import build_d1_custody_reader

        if settings.custody_database_url is None:  # Settings validation prevents this
            raise AdapterNotAvailable(f"{port}={key}: custody_database_url is not set")
        return build_d1_custody_reader(settings.custody_database_url)

    if status is AdapterStatus.PROPOSED:
        raise AdapterNotAvailable(
            f"{port}={key}: the production adapter ({contract}) is not implemented because the "
            "integration contract is still PROPOSED"
        )
    if settings.is_production:
        raise AdapterNotAvailable(f"{port}={key}: DEV-ONLY adapter refused in production")

    target = DEV_ONLY_FACTORIES.get((port, key))
    if target is None:
        raise AdapterNotAvailable(
            f"{port}={key}: DEV-ONLY adapter is planned for a later Phase 0 step"
        )
    module_name, factory_name = target.split(":")
    factory = getattr(importlib.import_module(module_name), factory_name)
    return factory(settings)
