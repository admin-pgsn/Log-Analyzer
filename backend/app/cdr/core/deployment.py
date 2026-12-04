"""Where the CDR parts live in this deployment, and the logins they use. Shared by the settings of each part.

The facts are the ones the CDR provisioning step (app/cdr/provisioning/common.py) works out for the parts that still run as processes of their
own: keep the two equal. The values come from the main application's settings (and, for the overrides the launcher also knew, the
environment of the main process: `CDR_DB_NAME`, `CDR_DB_NAME_<PART>`, `CDR_DB_SCHEMA_<PART>`, `CDR_DB_SSLMODE`).
"""

import os
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.core.config import Settings as ApplicationSettings

# The profiles of app/cdr/provisioning/common.py PROFILES.
PROFILES = {
    "india": {"msisdn_rule": "in-msisdn.v1", "source_tz": "Asia/Kolkata"},
    "nepal": {"msisdn_rule": "np-msisdn.v1", "source_tz": "Asia/Kathmandu"},
}
# One schema for the whole CDR module (like IPDR's "ipdr"): the import tables, D1's read-only contract views, the audit store
# and the location tables are all in it. (They used to be cdr_d1, cdr_contract, cdr_audit and cdr_d3: provision.py moves them.)
CDR_SCHEMA = "cdr"
SCHEMAS = {"import": CDR_SCHEMA, "audit": CDR_SCHEMA, "location": CDR_SCHEMA}
# Names of the per-part overrides in the environment (kept from the launcher: D1 = import, D3 = location).
_ENV_PART = {"import": "D1", "audit": "AUDIT", "location": "D3"}


def profile(app_settings: "ApplicationSettings") -> dict[str, str]:
    return PROFILES[app_settings.cdr_profile]


def host(app_settings: "ApplicationSettings") -> str:
    return app_settings.cdr_db_host or app_settings.postgres_host


def port(app_settings: "ApplicationSettings") -> int:
    return app_settings.cdr_db_port or app_settings.postgres_port


def database(app_settings: "ApplicationSettings", part: str) -> str:
    """The database a part lives in: CDR_DB_NAME_<PART>, else CDR_DB_NAME, else the main database."""
    return (os.environ.get(f"CDR_DB_NAME_{_ENV_PART[part]}", "").strip() or os.environ.get("CDR_DB_NAME", "").strip()
            or app_settings.postgres_db)


def schema(part: str) -> str:
    return os.environ.get(f"CDR_DB_SCHEMA_{_ENV_PART[part]}", "").strip() or SCHEMAS[part]


def sslmode() -> str:
    return os.environ.get("CDR_DB_SSLMODE", "").strip() or "prefer"


# One login for every module (KH_DB_USER / KH_DB_PASSWORD). Unset (the default): each part keeps its own login, as before.
# Set: every part connects as that login, and a part that relied on its own login's search_path (a setting of that login) gets
# the same path from its connection instead ("-c search_path=..."). The rights of the one login are granted in the database.
ROLE_SEARCH_PATH = {  # the search_path each part's own login has in the database
    "cdr_it_migrator": CDR_SCHEMA, "cdr_it_audit_r": CDR_SCHEMA, "cdr_it_audit_w": CDR_SCHEMA, "d3_app": f"{CDR_SCHEMA},public",
}


def single_login() -> tuple[str, str] | None:
    user, password = os.environ.get("KH_DB_USER", "").strip(), os.environ.get("KH_DB_PASSWORD", "")
    return (user, password) if user and password else None


def login(app_settings: "ApplicationSettings", role: str) -> tuple[str, str]:
    """(user, password) a part connects with: the one login when it is configured, else the part's own derived login."""
    return single_login() or (role, login_password(app_settings, role))


def pg_options(role: str) -> str | None:
    """libpq `options` giving the one login the search_path the part's own login has (None when parts keep their own logins)."""
    path = ROLE_SEARCH_PATH.get(role)
    return f"-c search_path={path}" if single_login() and path else None


def login_password(app_settings: "ApplicationSettings", role: str) -> str:
    """The password the provisioning step gave a CDR login: HMAC of the master secret (app/cdr/provisioning/common.py role_password)."""
    from app.cdr_host.keys import derive  # keys imports the main settings

    return derive(app_settings, f"pw:{role}")
