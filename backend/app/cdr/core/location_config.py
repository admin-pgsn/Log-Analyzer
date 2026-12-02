"""Application settings and the adapter registry.

Every external dependency of Developer 3 is reached through a *port* (interface).
Each port has adapters, and every adapter is classified as either:

* ``PROPOSED``  - production adapter for an integration contract that is still PROPOSED
                  (it will only be implemented once the contract is FINAL), or
* ``DEV_ONLY``  - development / sample adapter that must never run in production.

Settings default to the production adapters so that a missing or incomplete
configuration can never silently fall back to DEV-ONLY stubs. Development and
test environments must opt in to DEV-ONLY adapters explicitly.
"""

from __future__ import annotations

from enum import StrEnum
from functools import lru_cache

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

__version__ = "0.1.0"  # of the location & reports part (it was the version of its own package)

SAMPLE_DATASET = "SAMPLE-D3-v1"
SERVICE_NAME = "cdr-d3-location-investigation"


class Environment(StrEnum):
    DEVELOPMENT = "development"
    TEST = "test"
    PRODUCTION = "production"


class AdapterStatus(StrEnum):
    PROPOSED = "proposed"
    DEV_ONLY = "dev_only"


# port name -> adapter key -> (status, contract reference)
ADAPTER_REGISTRY: dict[str, dict[str, tuple[AdapterStatus, str]]] = {
    "identity_provider": {
        "platform_oidc": (AdapterStatus.PROPOSED, "C-10 identity/MFA/roles"),
        "dev_stub": (AdapterStatus.DEV_ONLY, "stub identity provider"),
    },
    "case_access": {
        "platform_case_access": (AdapterStatus.PROPOSED, "C-09 case membership"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "sample case memberships"),
    },
    # Step 7 (Stage 7.1): decision point for D3's protected operations.
    "authorization_service": {
        "platform_authz": (AdapterStatus.PROPOSED, "C-15 authorization decision"),
        "dev_policy": (AdapterStatus.DEV_ONLY, "SAMPLE policy fixture"),
    },
    "key_provider": {
        "platform_kms": (AdapterStatus.PROPOSED, "C-11 key management"),
        "dev_local": (AdapterStatus.DEV_ONLY, "local test keys"),
    },
    "malware_scanner": {
        "clamav_clamd": (AdapterStatus.PROPOSED, "scanner choice pending Purchaser decision"),
        "dev_marker": (AdapterStatus.DEV_ONLY, "marker-based test scanner"),
    },
    "cdr_record_source": {
        "dev1_db_view": (AdapterStatus.PROPOSED, "C-01 read-only view"),
        "dev1_api": (AdapterStatus.PROPOSED, "C-01 HTTP API"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "SAMPLE CDR records"),
    },
    "evidence_source": {
        "dev1_api": (AdapterStatus.PROPOSED, "C-04 evidence metadata + stream"),
        "dev1_db_view": (AdapterStatus.PROPOSED, "C-04 evidence metadata from D1 contract view"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "SAMPLE evidence files"),
    },
    "finding_source": {
        "dev2_api": (AdapterStatus.PROPOSED, "C-07 findings envelope"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "SAMPLE D2 findings"),
    },
    "audit_store": {
        "shared_audit_api": (AdapterStatus.PROPOSED, "C-05 shared audit store"),
        "dev_stub": (AdapterStatus.DEV_ONLY, "local stub audit store"),
    },
    "custody_store": {
        "shared_custody_api": (AdapterStatus.PROPOSED, "C-06 shared custody store"),
        "dev_stub": (AdapterStatus.DEV_ONLY, "local stub custody store"),
    },
    "notifier": {
        "platform_notifications": (AdapterStatus.PROPOSED, "C-12 notifications"),
        "dev_log": (AdapterStatus.DEV_ONLY, "log-only notifier"),
    },
    # Step 8 (decision O-2): READ access to the shared audit (C-05) and custody (C-06)
    # stores, separate from the Step 6 delivery ports above.
    "audit_query": {
        "shared_audit_query_api": (AdapterStatus.PROPOSED, "C-05 shared audit store query"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "SAMPLE audit events"),
    },
    "custody_query": {
        "shared_custody_query_api": (AdapterStatus.PROPOSED, "C-06 shared custody store query"),
        "dev1_custody_view": (AdapterStatus.PROPOSED, "C-06 D1 custody events from contract view"),
        "dev_sample": (AdapterStatus.DEV_ONLY, "SAMPLE custody events"),
    },
}

PRODUCTION_DEFAULTS: dict[str, str] = {
    "identity_provider": "platform_oidc",
    "case_access": "platform_case_access",
    "authorization_service": "platform_authz",
    "key_provider": "platform_kms",
    "malware_scanner": "clamav_clamd",
    "cdr_record_source": "dev1_db_view",
    "evidence_source": "dev1_api",
    "finding_source": "dev2_api",
    "audit_store": "shared_audit_api",
    "custody_store": "shared_custody_api",
    "notifier": "platform_notifications",
    "audit_query": "shared_audit_query_api",  # Step 8
    "custody_query": "shared_custody_query_api",  # Step 8
}


class Settings(BaseSettings):
    """Settings are read from ``D3_*`` environment variables (or constructor arguments)."""

    model_config = SettingsConfigDict(env_prefix="D3_", extra="forbid")

    # Required on purpose: the environment must always be stated explicitly.
    environment: Environment
    debug: bool = False
    api_prefix: str = "/api/cdr"

    identity_provider: str = PRODUCTION_DEFAULTS["identity_provider"]
    case_access: str = PRODUCTION_DEFAULTS["case_access"]
    authorization_service: str = PRODUCTION_DEFAULTS["authorization_service"]
    key_provider: str = PRODUCTION_DEFAULTS["key_provider"]
    malware_scanner: str = PRODUCTION_DEFAULTS["malware_scanner"]
    cdr_record_source: str = PRODUCTION_DEFAULTS["cdr_record_source"]
    evidence_source: str = PRODUCTION_DEFAULTS["evidence_source"]
    finding_source: str = PRODUCTION_DEFAULTS["finding_source"]
    audit_store: str = PRODUCTION_DEFAULTS["audit_store"]
    custody_store: str = PRODUCTION_DEFAULTS["custody_store"]
    notifier: str = PRODUCTION_DEFAULTS["notifier"]
    audit_query: str = PRODUCTION_DEFAULTS["audit_query"]  # Step 8
    custody_query: str = PRODUCTION_DEFAULTS["custody_query"]  # Step 8

    request_id_header: str = Field(default="X-Request-ID")

    # Time limit for every identity / authorization / case-access port call (Step 7).
    # A timeout is treated as "cannot decide" (deny), never as allow.
    security_call_timeout_seconds: float = Field(default=5.0, gt=0, le=30)
    # Request limits (Step 7, plan Stage 7.7; values PROPOSED, decision D-14).
    max_json_body_bytes: int = Field(default=1024 * 1024, ge=1024, le=16 * 1024 * 1024)
    max_json_depth: int = Field(default=32, ge=2, le=256)
    max_query_range_days: int = Field(default=366, ge=1, le=3660)
    max_page_size: int = Field(default=500, ge=1, le=5000)
    # Audience every principal must carry for this module (C-10, PROPOSED value).
    security_audience: str = Field(default="cdr-d3", pattern=r"^[\x21-\x7e]{1,256}$")
    # Step 8 (decision O-7): time limit for every data-port call (CDR records, evidence
    # metadata, findings, audit/custody queries, notifications) and, separately, for each
    # chunk of an evidence stream. A timeout is "unavailable" (HTTP 503), never partial data.
    source_call_timeout_seconds: float = Field(default=10.0, gt=0, le=60)
    evidence_chunk_timeout_seconds: float = Field(default=10.0, gt=0, le=60)

    # Runtime connection (least-privileged role d3_app). Migrations use a separate owner
    # connection supplied only to Alembic (D3_MIGRATION_DATABASE_URL), never to the app.
    database_url: SecretStr | None = None

    # S5-C: Developer 1's read-only ``c01.v1`` view (cdr_contract.cdr_records_v1). OFF by
    # default: the adapter ``dev1_db_view`` stays unavailable (and dev/test keep ``dev_sample``)
    # unless D3_D1_VIEW_ENABLED=true AND D3_D1_DATABASE_URL names a read-only login that is a
    # member of ``cdr_contract_reader``. This URL is separate from the D3 database URL, is never
    # logged or returned, and is not used for anything but SELECT on the view.
    d1_view_enabled: bool = False
    d1_database_url: SecretStr | None = None

    # S6-B (C-05): read D2's audit events from the shared audit database for GET /audit. OFF by
    # default (the adapter ``shared_audit_query_api`` stays unavailable). Needs
    # ``audit_query=shared_audit_query_api`` and a login with SELECT on ``audit_events`` ONLY.
    # The URL is never logged or returned.
    audit_read_enabled: bool = False
    audit_database_url: SecretStr | None = None

    # C-06: read D1's custody events and evidence metadata (views cdr_contract.custody_events_v1,
    # source_files_v1, cdr_records_v1). OFF by default (``dev1_custody_view`` / ``dev1_db_view``
    # stay unavailable). Needs ``custody_query=dev1_custody_view`` and a login that is a member
    # of ``cdr_contract_reader`` (SELECT on the contract views only). The URL is never logged or
    # returned.
    custody_read_enabled: bool = False
    custody_database_url: SecretStr | None = None

    # DEV-ONLY: keyring file for the dev_local key provider (generated by scripts/dev_setup.py).
    # Must be unset in production (enforced by app.cdr.core.location_safeguards).
    dev_keyring_file: str | None = None

    # Encrypted file store (Step 4). Root folder holds staging/, objects/, quarantine/,
    # orphaned/. Required only by components that store files.
    file_store_root: str | None = None
    file_max_bytes: int = Field(default=100 * 1024 * 1024, ge=1)
    file_chunk_bytes: int = Field(default=1024 * 1024, ge=4096, le=16 * 1024 * 1024)
    staging_stale_minutes: int = Field(default=60, ge=1)

    # Upload intake (Step 5). Per-type limits never exceed D3_FILE_MAX_BYTES (store limit).
    upload_csv_max_bytes: int = Field(default=50 * 1024 * 1024, ge=1)
    upload_xlsx_max_bytes: int = Field(default=25 * 1024 * 1024, ge=1)
    scanner_timeout_seconds: float = Field(default=120.0, gt=0, le=3600)

    # Outbox delivery (Step 6)
    outbox_batch_size: int = Field(default=50, ge=1, le=1000)
    outbox_max_attempts: int = Field(default=12, ge=1, le=1000)
    outbox_retry_base_seconds: float = Field(default=5.0, ge=0, le=3600)
    outbox_retry_max_seconds: float = Field(default=900.0, ge=0, le=86400)
    outbox_retry_jitter: float = Field(default=0.2, ge=0, le=1)
    outbox_delivery_timeout_seconds: float = Field(default=30.0, gt=0, le=600)
    outbox_lease_seconds: int = Field(default=120, ge=1, le=3600)
    outbox_poll_seconds: float = Field(default=5.0, gt=0, le=3600)
    outbox_stale_minutes: int = Field(default=60, ge=0)

    # DEV-ONLY: SQLite file used by the dev_stub audit/custody stores, and a comma-separated
    # list of destinations ("audit", "custody") to simulate as unavailable. Refused in
    # production (app.cdr.core.location_safeguards).
    dev_event_store_file: str | None = None
    dev_event_store_offline: str | None = None

    # Display masking of identifiers for low-privilege views (not a security control).
    mask_visible_prefix: int = Field(default=2, ge=0, le=4)
    mask_visible_suffix: int = Field(default=3, ge=0, le=4)

    @model_validator(mode="after")
    def _validate_adapters(self) -> Settings:
        unknown = [
            f"{port}={key!r} (allowed: {sorted(ADAPTER_REGISTRY[port])})"
            for port, key in self.adapter_selection().items()
            if key not in ADAPTER_REGISTRY[port]
        ]
        if unknown:
            raise ValueError("Unknown adapter selection: " + "; ".join(unknown))
        if self.d1_view_enabled:
            if self.cdr_record_source != "dev1_db_view":
                raise ValueError("d1_view_enabled requires cdr_record_source=dev1_db_view")
            if self.d1_database_url is None or not self.d1_database_url.get_secret_value().strip():
                raise ValueError("d1_view_enabled requires d1_database_url (read-only login)")
        if self.audit_read_enabled:
            if self.audit_query != "shared_audit_query_api":
                raise ValueError("audit_read_enabled requires audit_query=shared_audit_query_api")
            if self.audit_database_url is None or not self.audit_database_url.get_secret_value().strip():
                raise ValueError("audit_read_enabled requires audit_database_url (read-only login)")
        if self.custody_read_enabled:
            if self.custody_query != "dev1_custody_view":
                raise ValueError("custody_read_enabled requires custody_query=dev1_custody_view")
            if self.evidence_source not in ("dev1_db_view", "dev_sample", "dev1_api"):
                raise ValueError("custody_read_enabled: unsupported evidence_source")
            if (
                self.custody_database_url is None
                or not self.custody_database_url.get_secret_value().strip()
            ):
                raise ValueError("custody_read_enabled requires custody_database_url (read-only login)")
        # Empty = the routes are at the root of the application (the main application mounts it at /api/cdr).
        if self.api_prefix and (not self.api_prefix.startswith("/") or self.api_prefix.endswith("/")):
            raise ValueError("api_prefix must be empty, or start with '/' and not end with '/'")
        if self.outbox_lease_seconds <= self.outbox_delivery_timeout_seconds:
            raise ValueError(
                "outbox_lease_seconds must be greater than outbox_delivery_timeout_seconds"
            )
        if self.outbox_retry_max_seconds < self.outbox_retry_base_seconds:
            raise ValueError("outbox_retry_max_seconds must be >= outbox_retry_base_seconds")
        return self

    def adapter_selection(self) -> dict[str, str]:
        return {port: getattr(self, port) for port in ADAPTER_REGISTRY}

    def adapter_status(self, port: str) -> AdapterStatus:
        return ADAPTER_REGISTRY[port][getattr(self, port)][0]

    @property
    def is_production(self) -> bool:
        return self.environment is Environment.PRODUCTION


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]  # values come from the environment
