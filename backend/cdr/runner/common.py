"""Environment parsing and key derivation shared by provision.py and the run_d*.py launchers.

CDR-HOST: this module is new (not part of the vendored CDR code). Configuration comes ONLY from
environment variables set by the host supervisor; there is no secrets file and no .env.

Contract (see backend/cdr/README.md):
  CDR_SECRET                       master secret; every role password / key is derived from it
  CDR_DB_HOST, CDR_DB_PORT         PostgreSQL instance
  CDR_DB_ADMIN_USER/_PASSWORD      superuser, used ONLY by provision.py
  CDR_DATA_DIR                     writable folder (d1-evidence, d1-spool, d3-store, d3-dev-keyring.json)
  CDR_D2_PORT, CDR_D3_PORT, CDR_D3_TOKEN_PORT   loopback ports (D1, the import service, runs inside the main application)
  CDR_PROFILE                      india (default) | nepal
Optional: CDR_DB_SSLMODE (default "prefer").
One database, one schema per service: CDR_DB_NAME (default: POSTGRES_DB, else casesdb) holds the schemas cdr_d1 (D1),
cdr_contract (D1's read-only views), cdr_audit (D2's shared audit store) and cdr_d3 (D3). CDR_DB_NAME_D1/_AUDIT/_D3 and
CDR_DB_SCHEMA_D1/_AUDIT/_D3 override a single name; each service's login finds its tables through a per-role
search_path set by provision.py, so the services' SQL does not name the schema.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import sys
from pathlib import Path

CDR_ROOT = Path(__file__).resolve().parents[1]  # .../backend/cdr
BACKEND_DIR = CDR_ROOT.parent  # the main backend: the import service (D1) lives in its package app.cdr
D2_DIR = CDR_ROOT / "d2"
D3_DIR = CDR_ROOT / "d3"
DB_DIR = CDR_ROOT / "db"

# Fixed values of the reference ("isolated integration") stack that the host relies on.
JWT_ISSUER = "cdr-it-session"
JWT_AUDIENCE = "cdr-import-it"
JWT_ALGORITHM = "HS256"
D3_SUBJECT_PREFIX = "SAMPLE-D3-v1-user-it-"

# Roles of the reference stack. Passwords are derive("pw:<role>"). The two reference superusers
# (cdr_it_admin, cdr_it_d3super) are NOT created: CDR_DB_ADMIN_USER takes their place.
LOGIN_ROLES = (
    "cdr_it_migrator",  # owns the D1 database; D1 API runtime + alembic login
    "cdr_it_reader",    # D3 reads D1's contract views
    "cdr_it_d2",        # D2 reads D1's contract view
    "cdr_it_audit_w",   # D2 writes the shared audit store
    "cdr_it_audit_r",   # D3 reads the shared audit store
    "d3_owner",         # D3 migrations (owns schema cdr_d3)
    "d3_app",           # D3 runtime
)
GROUP_ROLES = ("cdr_contract_reader",)  # NOLOGIN, SELECT on cdr_contract.* views

PROFILES = {
    "india": {"msisdn_rule": "in-msisdn.v1", "source_tz": "Asia/Kolkata", "d3_tower_profile": "india"},
    "nepal": {"msisdn_rule": "np-msisdn.v1", "source_tz": "Asia/Kathmandu", "d3_tower_profile": "nepal"},
}


class ConfigError(SystemExit):
    def __init__(self, message: str) -> None:
        super().__init__(f"CDR configuration error: {message}")


def require_env(name: str) -> str:
    value = os.environ.get(name, "")
    if not value.strip():
        raise ConfigError(f"environment variable {name} is required")
    return value


def derive(label: str, secret: str | None = None) -> str:
    """hex(HMAC-SHA256(CDR_SECRET, label)). Labels: 'pw:<role>', 'd1-jwt', 'internal', 'd3-keyring'."""
    secret = require_env("CDR_SECRET") if secret is None else secret
    return hmac.new(secret.encode(), label.encode(), hashlib.sha256).hexdigest()


def role_password(role: str) -> str:
    return derive(f"pw:{role}")


def int_env(name: str) -> int:
    raw = require_env(name)
    try:
        value = int(raw)
    except ValueError:
        raise ConfigError(f"{name} must be an integer, got {raw!r}") from None
    if not 1 <= value <= 65535:
        raise ConfigError(f"{name} must be a TCP port, got {value}")
    return value


def profile() -> dict[str, str]:
    name = os.environ.get("CDR_PROFILE", "india").strip().lower() or "india"
    if name not in PROFILES:
        raise ConfigError(f"CDR_PROFILE must be one of {', '.join(PROFILES)}; got {name!r}")
    return PROFILES[name]


def db_host() -> str:
    return require_env("CDR_DB_HOST")


def db_port() -> int:
    return int_env("CDR_DB_PORT")


def sslmode() -> str:
    return os.environ.get("CDR_DB_SSLMODE", "prefer").strip() or "prefer"


def main_database() -> str:
    """The database every CDR service lives in (one schema each): CDR_DB_NAME, else the case database, else casesdb."""
    return os.environ.get("CDR_DB_NAME", "").strip() or os.environ.get("POSTGRES_DB", "").strip() or "casesdb"


def db_name(which: str) -> str:
    """which: 'd1' | 'audit' | 'd3'."""
    return os.environ.get(f"CDR_DB_NAME_{which.upper()}", "").strip() or main_database()


SCHEMAS = {"d1": "cdr_d1", "audit": "cdr_audit", "d3": "cdr_d3"}
CONTRACT_SCHEMA = "cdr_contract"  # D1's read-only views for D2 and D3; created and owned by D1's migrations


def schema(which: str) -> str:
    """The schema of a service inside its database. which: 'd1' | 'audit' | 'd3'."""
    return os.environ.get(f"CDR_DB_SCHEMA_{which.upper()}", "").strip() or SCHEMAS[which]


def data_dir() -> Path:
    path = Path(require_env("CDR_DATA_DIR")).expanduser().resolve()
    path.mkdir(parents=True, exist_ok=True)
    return path


def pg_url(role: str, database: str, driver: str = "postgresql") -> str:
    """URL for one of the derived-password roles (passwords are hex, so no quoting is needed)."""
    return f"{driver}://{role}:{role_password(role)}@{db_host()}:{db_port()}/{database}?sslmode={sslmode()}"


def prepare_child(backend_dir: Path) -> None:
    """Make `import app` resolve to ONE vendored backend (all three call their package `app`)."""
    sys.path[:0] = [str(backend_dir)]
    os.chdir(backend_dir)


def d1_env() -> dict[str, str]:
    """Environment of the import schema's MIGRATION run (backend/cdr_alembic/import/env.py reads it through
    app.cdr.core.config.Settings, whose variables all start with CDR_D1_). The running application does not use this: it builds
    the same settings from the main application's (app.cdr.core.config.settings_from_application) - keep the two equal."""
    prof = profile()
    data = data_dir()
    values = {
        "DB_HOST": db_host(), "DB_PORT": str(db_port()), "DB_NAME": db_name("d1"),
        "DB_USER": "cdr_it_migrator", "DB_PASSWORD": role_password("cdr_it_migrator"), "DB_SSLMODE": sslmode(),
        "EVIDENCE_STORAGE_DIR": str(data / "d1-evidence"), "UPLOAD_TEMP_DIR": str(data / "d1-spool"),
        "CDR_ACTIVE_MSISDN_RULE": prof["msisdn_rule"], "CDR_DEFAULT_SOURCE_TIMEZONE": prof["source_tz"],
    }
    env = {f"CDR_D1_{key}": value for key, value in values.items()}
    env["D1_DB_SCHEMA"] = schema("d1")  # read by the view migrations directly (they name the tables' schema; default public)
    return env
