"""CDR import settings.

Two ways to get them:
* `get_settings()`: what the running application uses. Built from the main application's settings (see
  `settings_from_application`), with exactly the values the CDR launcher used to give the import service. Nothing is read from
  the environment, so no variable of the main process can change them.
* `Settings()`: read from `CDR_D1_*` environment variables. Used by the migration run (backend/cdr_alembic/import/env.py),
  which the provisioning step starts with those variables set (backend/cdr/runner/common.py `d1_env`).

Credentials are never hardcoded: `DB_PASSWORD` has no default; the login's password is derived from the CDR master secret.
"""

import os
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

if TYPE_CHECKING:
    from app.core.config import Settings as ApplicationSettings

PROJECT_ROOT = Path(__file__).resolve().parents[3]  # the backend folder
ASN1_PROFILES = Path(__file__).resolve().parents[1] / "asn1_profiles"  # app/cdr/asn1_profiles

# Role names that are PostgreSQL superusers by convention. The application must
# connect as its own least-privilege role (e.g. `cdr_app`), never as one of these.
FORBIDDEN_DB_USERS = frozenset({"postgres"})

SslMode = Literal["disable", "allow", "prefer", "require", "verify-ca", "verify-full"]
SECURE_SSL_MODES = frozenset({"require", "verify-ca", "verify-full"})

# Formats the database accepts (must match app.cdr.models.enums.FileFormat; a unit test
# checks this). ALLOWED_FILE_EXTENSIONS may narrow the list but not extend it.
SUPPORTED_FILE_FORMATS = frozenset({"csv", "xls", "xlsx", "xml", "asn1", "ipdr"})

# Allowance for multipart boundaries and form fields when limiting request size.
MULTIPART_OVERHEAD_BYTES = 1024 * 1024


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="CDR_D1_",  # CDR_D1_DB_HOST, ...: D2 and D3 share the process now, so no unprefixed names
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "CDR Analysis - Import Service"
    app_env: Literal["development", "test", "production"] = "development"
    app_debug: bool = False

    # Database (PostgreSQL)
    db_host: str = "localhost"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "cdr_analysis"
    db_user: str = "cdr_app"
    db_password: SecretStr
    db_sslmode: SslMode = "prefer"
    db_connect_timeout: int = Field(default=5, ge=1, description="Seconds")
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout: int = Field(default=30, ge=1, description="Seconds")
    db_pool_recycle: int = Field(default=1800, ge=-1, description="Seconds; -1 disables")
    db_echo: bool = False

    # Uploads and evidence storage. The limits are PROVISIONAL defaults (open decision
    # #8) and the local-disk storage backend is provisional too (#7).
    evidence_storage_dir: Path = Path("storage/evidence")
    max_upload_size_mb: int = Field(default=100, ge=1, description="Per file")
    max_files_per_upload: int = Field(default=20, ge=1)
    allowed_file_extensions: str = "csv,xls,xlsx,xml,asn1,ipdr"  # asn1 needs a valid profile (ASN1_PROFILE_DIR)
    # Optional operator names offered in the UI (comma-separated). Free text is always
    # accepted; there is no shared operator registry yet.
    known_operators: str = ""
    # MSISDN rule used to canonicalise NEW rows (supported-rule registry, India migration
    # Phase 2A). Default np-msisdn.v1 keeps today's behaviour; set in-msisdn.v1 for the India
    # deployment. Stored rows keep the rule they were written under and are never rewritten.
    cdr_active_msisdn_rule: str = "np-msisdn.v1"
    # Source time zone PROPOSED (preselected, never applied unconfirmed) in the import wizard.
    # Empty = the default of the active rule (Asia/Kolkata for in-msisdn.v1, Asia/Kathmandu for
    # np-msisdn.v1). The server still applies no zone without the analyst's confirmation.
    cdr_default_source_timezone: str | None = None
    # Contract fields every row must have (comma-separated), as agreed in the shared
    # contract (#1/#27). Empty = none enforced. case_id/import_id/source_file are
    # system-assigned and cannot be listed.
    required_cdr_fields: str = ""
    # Folder with ASN.1 decoding profiles (JSON + ASN.1 modules supplied by the team;
    # see config/asn1_profiles/README.md). Relative paths resolve from the project root.
    asn1_profile_dir: Path = ASN1_PROFILES

    # Duplicate records within a case (provisional, #11/#28): "skipped" (default) stores
    # only the first occurrence and logs each repeat in duplicate_detections; "flagged"
    # also stores the repeat, linked to the first. Either way duplicates are counted only
    # in duplicate_rows, never in accepted_rows.
    duplicate_record_action: Literal["flagged", "skipped"] = "skipped"

    # HTTP / integration
    api_prefix: str = ""  # e.g. "/api/v1" once the shared base path is agreed (#2)
    cors_allowed_origins: str = ""  # comma-separated frontend origins; empty = CORS off
    trusted_proxies: str = ""  # comma-separated proxy IPs whose X-Forwarded-For is trusted
    # Where uploads are spooled while the request is parsed (#40). Empty = system temp.
    upload_temp_dir: Path | None = None

    # Concurrency: processing is serialized per case (advisory lock) so duplicate
    # detection sees every earlier file. Waiting longer than this returns CASE_BUSY.
    processing_lock_timeout_seconds: int = Field(default=30, ge=1, le=3600)

    # Authentication (#3). Bearer JWTs from an external identity provider are verified
    # here; token issuance is outside Developer 1's scope. Claim names are configurable
    # because the shared identity contract is not agreed yet.
    # "session": the CDR session of the main application (the caller is the analyst of the open case, checked in front of this
    # service, app/cdr/api/session_guard.py). "jwt": bearer tokens of an identity provider. "disabled": development only.
    auth_mode: Literal["jwt", "disabled", "session"] = "jwt"
    auth_jwt_algorithm: str = "RS256"
    auth_jwt_key: SecretStr | None = None  # HMAC secret or PEM public key
    auth_jwt_key_file: Path | None = None  # alternative: file with the PEM public key
    auth_jwt_issuer: str | None = None
    auth_jwt_audience: str | None = None
    auth_leeway_seconds: int = Field(default=30, ge=0, le=300)
    auth_subject_claim: str = "sub"
    auth_case_claim: str = "case_ids"  # list of case_ids the caller may access
    auth_roles_claim: str = "roles"
    auth_all_cases_role: str | None = None  # role granting access to every case

    # Migrations may use a separate, more privileged login (#18). If unset, the
    # application credentials are used. With an owner role, migrations SET ROLE to it
    # so new objects are owned by the owner role and not by the login.
    migration_db_user: str | None = None
    migration_db_password: SecretStr | None = None
    migration_owner_role: str | None = None

    @field_validator("cdr_active_msisdn_rule")
    @classmethod
    def _validate_msisdn_rule(cls, value: str) -> str:
        from app.cdr.services.msisdn_dispatch import require_supported

        return require_supported(value.strip())

    @field_validator("cdr_default_source_timezone", mode="before")
    @classmethod
    def _validate_default_source_timezone(cls, value):
        if value is None or not str(value).strip():
            return None
        from zoneinfo import ZoneInfo

        name = str(value).strip()
        try:
            ZoneInfo(name)
        except Exception:
            raise ValueError(f"CDR_DEFAULT_SOURCE_TIMEZONE {name!r} is not a known IANA time zone.") from None
        return name

    @property
    def default_source_timezone(self) -> str:
        from app.cdr.services.country_profile import default_source_timezone

        return self.cdr_default_source_timezone or default_source_timezone(self.cdr_active_msisdn_rule)

    @field_validator("auth_jwt_algorithm")
    @classmethod
    def _validate_algorithm(cls, value: str) -> str:
        allowed = {"HS256", "HS384", "HS512", "RS256", "RS384", "RS512",
                   "ES256", "ES384", "ES512", "PS256", "PS384", "PS512"}
        if value not in allowed:
            raise ValueError(f"AUTH_JWT_ALGORITHM must be one of {', '.join(sorted(allowed))}.")
        return value

    @field_validator("auth_all_cases_role", "auth_jwt_issuer", "auth_jwt_audience",
                     "auth_jwt_key", "auth_jwt_key_file", "migration_db_user",
                     "migration_db_password", "migration_owner_role", mode="before")
    @classmethod
    def _blank_is_none(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("migration_db_user")
    @classmethod
    def _reject_superuser_migrator(cls, value: str | None) -> str | None:
        if value is not None and value.strip().lower() in FORBIDDEN_DB_USERS:
            raise ValueError("Migrations must not run as a PostgreSQL superuser.")
        return value

    @field_validator("max_upload_size_mb", "max_files_per_upload", mode="before")
    @classmethod
    def _blank_means_default(cls, value, info):
        if value is None or (isinstance(value, str) and not value.strip()):
            return cls.model_fields[info.field_name].default
        return value

    @field_validator("evidence_storage_dir", "upload_temp_dir", "asn1_profile_dir")
    @classmethod
    def _resolve_storage_dir(cls, value: Path | None) -> Path | None:
        # Relative paths are relative to the project root, not the working directory.
        if value is None:
            return None
        return (value if value.is_absolute() else PROJECT_ROOT / value).resolve()

    @field_validator("upload_temp_dir", mode="before")
    @classmethod
    def _blank_dir_is_none(cls, value):
        return None if isinstance(value, str) and not value.strip() else value

    @field_validator("api_prefix")
    @classmethod
    def _validate_prefix(cls, value: str) -> str:
        value = value.strip().rstrip("/")
        if value and (not value.startswith("/") or " " in value):
            raise ValueError("API_PREFIX must be empty or start with '/', e.g. /api/v1.")
        return value

    @staticmethod
    def _split(value: str) -> list[str]:
        return [part.strip() for part in value.split(",") if part.strip()]

    @field_validator("required_cdr_fields")
    @classmethod
    def _validate_required(cls, value: str) -> str:
        names = [n.strip() for n in value.split(",") if n.strip()]
        allowed = {"record_id", "a_party", "b_party", "timestamp", "duration_seconds", "call_type",
                   "imei", "imsi", "tower_id", "lac", "operator", "network_type"}
        unknown = sorted(set(names) - allowed)
        if unknown:
            raise ValueError(f"REQUIRED_CDR_FIELDS has unknown or system-assigned fields: {', '.join(unknown)}.")
        return ",".join(dict.fromkeys(names))

    @property
    def required_fields(self) -> tuple[str, ...]:
        return tuple(self._split(self.required_cdr_fields))

    @property
    def operators(self) -> list[str]:
        return self._split(self.known_operators)

    @property
    def cors_origins(self) -> list[str]:
        return self._split(self.cors_allowed_origins)

    @property
    def trusted_proxy_hosts(self) -> list[str]:
        return self._split(self.trusted_proxies)

    @field_validator("allowed_file_extensions")
    @classmethod
    def _validate_extensions(cls, value: str) -> str:
        extensions = {part.strip().lower().lstrip(".") for part in value.split(",") if part.strip()}
        if not extensions:
            raise ValueError("ALLOWED_FILE_EXTENSIONS must list at least one format.")
        unsupported = extensions - SUPPORTED_FILE_FORMATS
        if unsupported:
            raise ValueError(
                f"Unsupported file extensions: {', '.join(sorted(unsupported))}. "
                f"Supported: {', '.join(sorted(SUPPORTED_FILE_FORMATS))}."
            )
        return ",".join(sorted(extensions))

    @property
    def allowed_extensions(self) -> frozenset[str]:
        return frozenset(self.allowed_file_extensions.split(","))

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024

    @property
    def max_upload_request_bytes(self) -> int:
        """Upper bound for a whole multipart upload request."""
        return self.max_files_per_upload * self.max_upload_size_bytes + MULTIPART_OVERHEAD_BYTES

    @field_validator("db_user")
    @classmethod
    def _reject_superuser(cls, value: str) -> str:
        if value.strip().lower() in FORBIDDEN_DB_USERS:
            raise ValueError(
                "The application must not connect as a PostgreSQL superuser; "
                "use the dedicated application role (e.g. cdr_app)."
            )
        return value

    @field_validator("db_password")
    @classmethod
    def _require_password(cls, value: SecretStr) -> SecretStr:
        if not value.get_secret_value():
            raise ValueError("DB_PASSWORD must not be empty.")
        return value

    @model_validator(mode="after")
    def _enforce_production_tls(self) -> "Settings":
        if self.app_env == "production" and self.db_sslmode not in SECURE_SSL_MODES:
            raise ValueError(
                "In production DB_SSLMODE must be one of: "
                + ", ".join(sorted(SECURE_SSL_MODES))
            )
        return self

    @model_validator(mode="after")
    def _enforce_auth_rules(self) -> "Settings":
        if self.app_env == "production":
            if self.auth_mode == "disabled":
                raise ValueError("AUTH_MODE=disabled is not allowed in production.")
            if self.auth_mode == "jwt" and not (self.auth_jwt_issuer and self.auth_jwt_audience):
                raise ValueError("Production requires AUTH_JWT_ISSUER and AUTH_JWT_AUDIENCE.")
        if "*" in self.cors_origins:
            raise ValueError("CORS_ALLOWED_ORIGINS must list explicit origins, not '*'.")
        if self.auth_jwt_key is not None and self.auth_jwt_algorithm.startswith("HS"):
            if len(self.auth_jwt_key.get_secret_value().encode()) < 32:
                raise ValueError("AUTH_JWT_KEY for HS* algorithms must be at least 32 bytes.")
        return self

    @property
    def migration_database_url(self) -> URL:
        if not self.migration_db_user:
            return self.database_url
        password = self.migration_db_password.get_secret_value() if self.migration_db_password else None
        return self.database_url.set(username=self.migration_db_user, password=password)

    @property
    def database_url(self) -> URL:
        """SQLAlchemy URL for psycopg 3. Special characters in the password are escaped
        by `URL.create`, and the password is masked whenever the URL is printed."""
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value(),
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )


# The profiles of backend/cdr/runner/common.py PROFILES (the launcher for D2 and D3 still lives there): keep them equal.
_PROFILES = {
    "india": {"msisdn_rule": "in-msisdn.v1", "source_tz": "Asia/Kolkata"},
    "nepal": {"msisdn_rule": "np-msisdn.v1", "source_tz": "Asia/Kathmandu"},
}
DB_LOGIN = "cdr_it_migrator"  # owns the import schema; the service's runtime login and the migration login at once


def settings_from_application(app_settings: "ApplicationSettings") -> Settings:
    """The import service's settings, from the main application's. Same values the CDR launcher set for the old sidecar
    (backend/cdr/runner/common.py d1_env): the shared database, the login whose password derives from the master secret, the
    evidence and spool folders under the CDR data folder, and the active country profile."""
    from app.cdr_host.keys import derive  # local import: keys imports the main settings

    profile = _PROFILES[app_settings.cdr_profile]
    data = app_settings.cdr_root_data
    database = (os.environ.get("CDR_DB_NAME_D1", "").strip() or os.environ.get("CDR_DB_NAME", "").strip()
                or app_settings.postgres_db)
    return Settings(
        db_host=app_settings.cdr_db_host or app_settings.postgres_host,
        db_port=app_settings.cdr_db_port or app_settings.postgres_port,
        db_name=database,
        db_user=DB_LOGIN,
        db_password=derive(app_settings, f"pw:{DB_LOGIN}"),
        db_sslmode=os.environ.get("CDR_DB_SSLMODE", "").strip() or "prefer",
        auth_mode="session",
        evidence_storage_dir=data / "d1-evidence",
        upload_temp_dir=data / "d1-spool",
        asn1_profile_dir=ASN1_PROFILES,
        cdr_active_msisdn_rule=profile["msisdn_rule"],
        cdr_default_source_timezone=profile["source_tz"],
    )


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings instance (cached): built from the main application's settings."""
    from app.core.config import get_settings as get_application_settings

    return settings_from_application(get_application_settings())
