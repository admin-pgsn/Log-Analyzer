"""Health and country profile of the search & analytics service (not case data, no secrets).

They used to be the root routes of the service (`/health`, `/api/profile`); the main application answers them at
`/api/cdr/proxy/d2-root/health` and `/api/cdr/proxy/d2-root/api/profile` (they were forwarded by app/api/cdr_proxy.py before the merge), behind the CDR session.
"""

import logging

from fastapi import HTTPException

from app.cdr.core.analytics_config import get_settings
from app.cdr.db.connections import get_connection
from app.cdr.utils.msisdn import supported_rule_versions

logger = logging.getLogger("cdr.api")


def health_check() -> dict:
    settings = get_settings()
    try:
        with get_connection() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
        return {"status": "healthy", "database": "connected", "auth_mode": settings.auth_mode}
    except Exception:
        logger.exception("Health check failed")
        raise HTTPException(status_code=500, detail="Database connection failed") from None


def country_profile() -> dict:
    """Deployment profile for the UI (not case data, no secrets): display time zone and label
    (stored instants are UTC), the active MSISDN rule and the rules the API understands."""
    settings = get_settings()
    return {
        "display_timezone": settings.timezone_name,
        "display_timezone_label": settings.timezone_label,
        "msisdn_rule_version": settings.msisdn_rule_version,
        "supported_msisdn_rules": list(supported_rule_versions()),
        "cdr_source": settings.cdr_source,
    }
