"""Application settings loaded from environment variables and the project .env file.

The .env location defaults to the project root (one level above ``backend/``) and can be
overridden with the IPDR_ENV_FILE environment variable (used by tests).
"""
from __future__ import annotations

import os
import re
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

# Merged into backend/app/ipdr/ — 3 levels up reaches the project root (/srv/case-search in Docker), 2 levels up the backend folder
# (/srv/case-search/backend), which holds the data/ folder (intake, exports, keys, checkpoints).
PROJECT_ROOT = Path(__file__).resolve().parents[3]
BACKEND_DIR = Path(__file__).resolve().parents[2]
DEFAULT_ENV_FILE = PROJECT_ROOT / ".env"

# PostgreSQL role names are interpolated (quoted) into GRANT statements by migrations, so they
# are restricted to plain lower-case identifiers.
ROLE_NAME_RE = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")


def env_file_path() -> Path:
    return Path(os.environ.get("IPDR_ENV_FILE", DEFAULT_ENV_FILE))


class ConfigurationError(RuntimeError):
    """Raised when required settings are missing or invalid."""


class Settings(BaseSettings):
    # env_prefix="IPDR_" means every field reads IPDR_<FIELD> from the environment,
    # preventing conflicts with the main backend's env vars (e.g. JWT_SECRET).
    model_config = SettingsConfigDict(extra="ignore", case_sensitive=True, env_prefix="IPDR_")

    DB_HOST: str = "localhost"
    DB_PORT: int = Field(default=5432, ge=1, le=65535)
    DB_NAME: str = "ipdr"
    DB_APP_USER: str
    DB_APP_PASSWORD: SecretStr
    # Schema-owner role: used only by Alembic migrations, never by the running API (SEC-02).
    DB_OWNER_USER: str = "ipdr_owner"
    DB_OWNER_PASSWORD: SecretStr | None = None
    DB_CONNECT_TIMEOUT_S: int = Field(default=3, ge=1, le=60)

    # Evidence copies of ingested files (SEC-04); git-ignored. One read-only copy per batch.
    INTAKE_DIR: Path = BACKEND_DIR / "data" / "intake"
    # File upload through the web UI (SEC-21): largest accepted file. The upload is staged under
    # INTAKE_DIR/.staging, received under custody like a CLI intake, then the staged copy is deleted.
    INGEST_MAX_UPLOAD_MB: int = Field(default=512, ge=1, le=10_240)

    API_HOST: str = "127.0.0.1"
    API_PORT: int = Field(default=8000, ge=1, le=65535)

    # Authentication (SEC-06). JWT_SECRET is generated into .env by tools/setup_db.py; the API refuses
    # to start without it. Tokens are short-lived; roles and account state are re-read on every request.
    JWT_SECRET: SecretStr | None = None
    JWT_TTL_MINUTES: int = Field(default=30, ge=5, le=480)
    LOGIN_MAX_FAILURES: int = Field(default=5, ge=3, le=20)
    LOGIN_LOCK_MINUTES: int = Field(default=15, ge=1, le=1440)
    # E10 (owner decision 2026-11-11): no unmasking step; every screen shows full identities (still audited).
    # True restores masking by default with case-scoped unmask grants (SEC-06 code kept; the backend suites and
    # the browser E2E switch it on so that feature stays tested).
    MASKING_ENABLED: bool = False
    UNMASK_REQUIRES_APPROVAL: bool = False
    UNMASK_MAX_MINUTES: int = Field(default=480, ge=5, le=1440)

    # Advanced search (SEC-08): server-side limits so one request cannot scan or return unbounded data.
    SEARCH_MAX_DAYS: int = Field(default=31, ge=1, le=366)
    SEARCH_MAX_LIMIT: int = Field(default=1000, ge=10, le=10000)
    SEARCH_TIMEOUT_S: int = Field(default=15, ge=1, le=300)

    # Exports (SEC-13). Packages are written read-only under EXPORT_DIR (git-ignored); the Ed25519 signing
    # key is created on first use at EXPORT_SIGNING_KEY (git-ignored ``keys/``). Prototype key handling.
    EXPORT_DIR: Path = BACKEND_DIR / "data" / "exports"
    EXPORT_SIGNING_KEY: Path = BACKEND_DIR / "data" / "keys" / "export_signing_ed25519.pem"
    EXPORT_MAX_ROWS: int = Field(default=50_000, ge=100, le=1_000_000)
    EXPORT_PDF_MAX_ROWS: int = Field(default=2_000, ge=10, le=20_000)
    EXPORT_TIMEOUT_S: int = Field(default=120, ge=5, le=1800)

    # Local security (SEC-19). MFA: comma-separated roles that must use authenticator codes; the TOTP secrets are
    # encrypted with the AES key at MFA_KEY (created on first use, git-ignored). "none" (or empty) means no role
    # requires MFA. Default "none" since 2026-11-11 (owner decision: no authenticator at the first sign-in; sign-in
    # is password only). X-02 is met by setting the roles here (e.g. "ipdr_user") or by the main application's SSO;
    # start-demo.ps1 -MfaRoles sets it for the demo server only. TLS: serve HTTPS when both files are set (``python -m app.tls keygen``). Audit
    # checkpoints: signed ledger positions written outside the database (``python -m app.admin checkpoint``).
    MFA_REQUIRED_ROLES: str = "none"
    MFA_KEY: Path = BACKEND_DIR / "data" / "keys" / "mfa_secrets.key"
    MFA_ISSUER: str = "IPDR Analysis (local)"
    TLS_CERT: Path | None = None
    TLS_KEY: Path | None = None
    CHECKPOINT_DIR: Path = BACKEND_DIR / "data" / "checkpoints"
    CHECKPOINT_KEY: Path = BACKEND_DIR / "data" / "keys" / "audit_checkpoint_ed25519.pem"

    # Web UI (SEC-14): the API serves the built frontend from the same origin (no CORS) when this folder
    # exists (``cd frontend; npm run build``). Development uses the Vite dev server with an /api proxy.
    FRONTEND_DIST: Path = PROJECT_ROOT / "frontend" / "ipdr-dist"  # the built IPDR screens

    # Integration (E22): comma-separated origins allowed to embed IPDR in an iframe (e.g. "http://localhost:8443").
    # Empty by default (no framing). Set in .env when integrating with the main application.
    EMBED_ORIGINS: str = ""
    # Shared secret for the /auth/embed-token endpoint used by the main application to get a token without
    # a password. Must be at least 32 characters. Leave empty to disable the endpoint.
    EMBED_SECRET: SecretStr | None = None

    def embed_origins(self) -> list[str]:
        return [o.strip().rstrip("/") for o in self.EMBED_ORIGINS.split(",") if o.strip()]

    def embed_secret(self) -> str | None:
        return self.EMBED_SECRET.get_secret_value() if self.EMBED_SECRET else None

    @field_validator("DB_APP_USER", "DB_OWNER_USER")
    @classmethod
    def _role_name_is_plain_identifier(cls, value: str) -> str:
        if not ROLE_NAME_RE.fullmatch(value):
            raise ValueError("must match ^[a-z_][a-z0-9_]{0,62}$")
        return value

    @field_validator("MFA_REQUIRED_ROLES")
    @classmethod
    def _known_roles(cls, value: str) -> str:
        from app.ipdr.security.permissions import ROLE_PERMISSIONS
        if value.strip().lower() == "none":
            return value
        unknown = [r for r in (x.strip() for x in value.split(",")) if r and r not in ROLE_PERMISSIONS]
        if unknown:
            raise ValueError(f"unknown roles {unknown}; use a subset of {sorted(ROLE_PERMISSIONS)}")
        return value

    def mfa_required_roles(self) -> frozenset[str]:
        if self.MFA_REQUIRED_ROLES.strip().lower() == "none":
            return frozenset()
        return frozenset(r.strip() for r in self.MFA_REQUIRED_ROLES.split(",") if r.strip())

    @model_validator(mode="after")
    def _owner_differs_from_app(self) -> "Settings":
        if self.DB_OWNER_USER == self.DB_APP_USER:
            raise ValueError("DB_OWNER_USER must differ from DB_APP_USER")
        return self

    def _url(self, user: str, password: str) -> URL:
        # URL.create escapes special characters in credentials safely.
        return URL.create(
            drivername="postgresql+psycopg",
            username=user,
            password=password,
            host=self.DB_HOST,
            port=self.DB_PORT,
            database=self.DB_NAME,
        )

    def database_url(self) -> URL:
        """Runtime (least-privilege) application connection. With one login for the whole application (KH_DB_USER and
        KH_DB_PASSWORD set) that login is used, with the search_path IPDR's own login has (see app/ipdr/db.py)."""
        import os

        user, password = os.environ.get("KH_DB_USER", "").strip(), os.environ.get("KH_DB_PASSWORD", "")
        if user and password:
            return self._url(user, password)
        return self._url(self.DB_APP_USER, self.DB_APP_PASSWORD.get_secret_value())

    def jwt_secret(self) -> str:
        """The token signing key; at least 32 characters (setup_db.py generates 64)."""
        if self.JWT_SECRET is None or len(self.JWT_SECRET.get_secret_value()) < 32:
            raise ConfigurationError("JWT_SECRET is missing or shorter than 32 characters. "
                                     "Run tools/setup_db.py to generate it.")
        return self.JWT_SECRET.get_secret_value()

    def owner_database_url(self) -> URL:
        """Schema-owner connection for migrations; requires DB_OWNER_PASSWORD."""
        if self.DB_OWNER_PASSWORD is None:
            raise ConfigurationError(
                "DB_OWNER_PASSWORD is not set. Run tools/setup_db.py to create the schema-owner role."
            )
        return self._url(self.DB_OWNER_USER, self.DB_OWNER_PASSWORD.get_secret_value())


def load_settings(env_file: Path | None = None) -> Settings:
    """Load settings; raise ConfigurationError naming every missing/invalid variable."""
    path = env_file if env_file is not None else env_file_path()
    try:
        return Settings(_env_file=path if path.exists() else None)
    except ValidationError as exc:
        problems = []
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"])
            problems.append(f"{name} ({err['msg']})")
        raise ConfigurationError(
            "Invalid or missing configuration: " + "; ".join(problems)
            + f". Set them in the environment or in {path}."
        ) from None


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return load_settings()
