"""Environment-based configuration for the Developer 2 search & analytics API.

All values are read from environment variables (``backend/.env`` is loaded by
``app.cdr.db.connections``). Defaults are safe for local development only.

Time (IB-3, OPEN-06): stored ``event_timestamp`` values are UTC instants and are
authoritative. ``DISPLAY_TIMEZONE`` is used only to show times and to build local calendar
buckets / date-only filters. Resolution order: ``DISPLAY_TIMEZONE``, then
``CDR_DEFAULT_DISPLAY_TIMEZONE``, then the default of the active MSISDN rule (``Asia/Kathmandu``
for ``np-msisdn.v1``, ``Asia/Kolkata`` for ``in-msisdn.v1``). ``Asia/Calcutta`` is read as
``Asia/Kolkata``. The old ``SOURCE_TIMEZONE`` setting (which re-interpreted naive source
timestamps) is removed: setting it is a configuration error. No zone is ever applied to a
timestamp that has no offset.

MSISDN rule (India migration Phase 2C): ``CDR_ACTIVE_MSISDN_RULE`` (default ``np-msisdn.v1``)
selects the rule used to normalise what an analyst types. Stored canonical values are read from
Developer 1 (``c01_view``) together with each row's own rule version.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.cdr.core import analytics_env as env
from app.cdr.utils.country_profile import (
    ENV_ACTIVE_MSISDN_RULE,
    ENV_DEFAULT_DISPLAY_TIMEZONE,
    MSISDN_RULES,
    default_display_timezone,
    normalise_timezone,
    timezone_label,
)


def _int(name: str, default: int) -> int:
    return int(env.getenv(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(env.getenv(name, str(default)))


def _list(name: str, default: str) -> list[str]:
    return [v.strip() for v in env.getenv(name, default).split(",") if v.strip()]


@dataclass(frozen=True)
class AnomalyThresholds:
    """Configurable thresholds for the rule-based anomaly indicators (D2-10)."""

    burst_min_records: int = 5            # >= N records ...
    burst_window_minutes: int = 10        # ... within W minutes for one number
    high_freq_pair_daily: int = 20        # >= N records between one pair on one day
    bulk_sms_min_messages: int = 50       # >= N outgoing SMS ...
    bulk_sms_min_recipients: int = 20     # ... to >= M distinct recipients in one day
    change_min_baseline_days: int = 3     # active days required before a spike can be judged
    change_ratio: float = 3.0             # day count >= ratio x trailing mean
    change_min_count: int = 10            # and >= this absolute count
    hour_shift_min_records: int = 10      # records needed in each half of the period
    hour_shift_night_delta: float = 0.30  # change in night-time share (0..1)
    imei_multi_number_min: int = 2        # numbers per IMEI to raise an indicator
    number_multi_imei_min: int = 2        # IMEIs per number to raise an indicator


CDR_SOURCES = ("legacy_table", "c01_view")


def _cdr_source() -> str:
    """Where CDR rows are read from (S5-B). ``legacy_table`` = Developer 2's own table (legacy,
    development-only); ``c01_view`` = Developer 1's read-only ``cdr.cdr_records_v1``."""
    name = (env.getenv("CDR_SOURCE") or "legacy_table").strip().lower()
    if name not in CDR_SOURCES:
        raise ConfigurationError(f"CDR_SOURCE must be one of {', '.join(CDR_SOURCES)}; got {name!r}.")
    return name


NEPAL_DISPLAY_TIMEZONE = "Asia/Kathmandu"  # legacy zone (np-msisdn.v1), only when that rule is chosen
INDIA_DISPLAY_TIMEZONE = "Asia/Kolkata"
DEFAULT_MSISDN_RULE = "in-msisdn.v1"  # India; np-msisdn.v1 (Nepal) is legacy and must be set explicitly
IMPLEMENTED_MSISDN_RULES = ("in-msisdn.v1", "np-msisdn.v1")


class ConfigurationError(RuntimeError):
    pass


def _msisdn_rule() -> str:
    name = (env.getenv(ENV_ACTIVE_MSISDN_RULE) or DEFAULT_MSISDN_RULE).strip()
    if name not in MSISDN_RULES or name not in IMPLEMENTED_MSISDN_RULES:
        raise ConfigurationError(
            f"{ENV_ACTIVE_MSISDN_RULE} must be one of {', '.join(IMPLEMENTED_MSISDN_RULES)}; got {name!r}."
        )
    return name


def _display_timezone(msisdn_rule: str = DEFAULT_MSISDN_RULE) -> str:
    if env.getenv("SOURCE_TIMEZONE"):
        raise ConfigurationError(
            "SOURCE_TIMEZONE is no longer supported: naive timestamps are not re-interpreted "
            "(OPEN-06). Remove it; use DISPLAY_TIMEZONE for display only."
        )
    name = (
        env.getenv("DISPLAY_TIMEZONE")
        or env.getenv(ENV_DEFAULT_DISPLAY_TIMEZONE)
        or default_display_timezone(msisdn_rule)
    ).strip()
    name = normalise_timezone(name)
    ZoneInfo(name)  # raises for unknown IANA names
    return name


@dataclass(frozen=True)
class Settings:
    timezone_name: str = INDIA_DISPLAY_TIMEZONE  # display only; stored instants are UTC
    msisdn_rule_version: str = DEFAULT_MSISDN_RULE  # rule for what the analyst types
    cdr_source: str = "legacy_table"  # or "c01_view" (S5-B); see CDR_SOURCES
    cors_origins: list[str] = field(default_factory=list)
    auth_mode: str = "development"
    dev_default_analyst: str = "dev-analyst"
    dev_allowed_cases: list[str] = field(default_factory=list)  # empty = all cases
    day_start_hour: int = 6
    night_start_hour: int = 22
    geo_api_base_url: str | None = None
    geo_api_timeout_seconds: float = 5.0
    max_supporting_ids: int = 1000
    anomaly: AnomalyThresholds = field(default_factory=AnomalyThresholds)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone_name)

    @property
    def timezone_label(self) -> str:
        return timezone_label(self.timezone_name)


def values_from_application(app_settings) -> dict[str, str]:
    """The values the service reads (core/analytics_env.py), from the main application's settings: what the CDR launcher gave
    the old process (backend/cdr/runner/run_d2.py). The caller of a request is the analyst of the CDR session (AUTH_MODE
    `session`); CDR rows come from the import schema's read-only contract view, and audit events go to the audit store, through
    two logins of their own."""
    from app.cdr.core import deployment

    profile = deployment.profile(app_settings)
    db_user, db_password = deployment.login(app_settings, "cdr_it_d2")
    audit_user, audit_password = deployment.login(app_settings, "cdr_it_audit_w")
    return {
        "DB_HOST": deployment.host(app_settings), "DB_PORT": str(deployment.port(app_settings)),
        "DB_NAME": deployment.database(app_settings, "import"),
        "DB_USER": db_user, "DB_PASSWORD": db_password,
        "DB_SSLMODE": deployment.sslmode(),
        "CDR_SOURCE": "c01_view", "AUTH_MODE": "session",
        "AUDIT_DB_NAME": deployment.database(app_settings, "audit"), "AUDIT_DB_USER": audit_user,
        "AUDIT_DB_PASSWORD": audit_password,
        # With one login for the whole application, the audit connection gets the search_path its own login had.
        "AUDIT_DB_OPTIONS": deployment.pg_options("cdr_it_audit_w") or "",
        # The check that the audit store is not the store of the CDR data compares these schemas too (db/audit_store.py).
        "DB_SCHEMA": deployment.schema("import"), "AUDIT_DB_SCHEMA": deployment.schema("audit"),
        "CORS_ORIGINS": "",  # the browser only ever talks to the main application (same origin)
        "DB_POOL_MAX": "16", "DB_POOL_MIN": "6",  # a page makes 5-10 calls at once
        ENV_ACTIVE_MSISDN_RULE: profile["msisdn_rule"],
    }


_configured = False


def ensure_configured() -> None:
    """Gives the service its values once (from the main application's settings). Safe to call again."""
    global _configured
    if not _configured:
        from app.core.config import get_settings as get_application_settings

        env.configure(values_from_application(get_application_settings()))
        _configured = True


@lru_cache
def get_settings() -> Settings:
    ensure_configured()
    settings = _build_settings()
    if settings.cdr_source == "c01_view":
        from app.cdr.db.audit_store import validate_configuration  # local import avoids a cycle

        validate_configuration()
    return settings


def _build_settings() -> Settings:
    rule = _msisdn_rule()
    return Settings(
        timezone_name=_display_timezone(rule),
        msisdn_rule_version=rule,
        cdr_source=_cdr_source(),
        cors_origins=_list("CORS_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"),
        auth_mode=env.getenv("AUTH_MODE", "development").lower(),
        dev_default_analyst=env.getenv("DEV_DEFAULT_ANALYST", "dev-analyst"),
        dev_allowed_cases=_list("DEV_ALLOWED_CASES", ""),
        day_start_hour=_int("DAY_START_HOUR", 6),
        night_start_hour=_int("NIGHT_START_HOUR", 22),
        geo_api_base_url=env.getenv("GEO_API_BASE_URL") or None,
        geo_api_timeout_seconds=_float("GEO_API_TIMEOUT_SECONDS", 5.0),
        max_supporting_ids=_int("MAX_SUPPORTING_IDS", 1000),
        anomaly=AnomalyThresholds(
            burst_min_records=_int("ANOMALY_BURST_MIN_RECORDS", 5),
            burst_window_minutes=_int("ANOMALY_BURST_WINDOW_MINUTES", 10),
            high_freq_pair_daily=_int("ANOMALY_HIGH_FREQ_PAIR_DAILY", 20),
            bulk_sms_min_messages=_int("ANOMALY_BULK_SMS_MIN_MESSAGES", 50),
            bulk_sms_min_recipients=_int("ANOMALY_BULK_SMS_MIN_RECIPIENTS", 20),
            change_min_baseline_days=_int("ANOMALY_CHANGE_MIN_BASELINE_DAYS", 3),
            change_ratio=_float("ANOMALY_CHANGE_RATIO", 3.0),
            change_min_count=_int("ANOMALY_CHANGE_MIN_COUNT", 10),
            hour_shift_min_records=_int("ANOMALY_HOUR_SHIFT_MIN_RECORDS", 10),
            hour_shift_night_delta=_float("ANOMALY_HOUR_SHIFT_NIGHT_DELTA", 0.30),
            imei_multi_number_min=_int("ANOMALY_IMEI_MULTI_NUMBER_MIN", 2),
            number_multi_imei_min=_int("ANOMALY_NUMBER_MULTI_IMEI_MIN", 2),
        ),
    )
