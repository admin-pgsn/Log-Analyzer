"""Database connectivity check used by the `/health/db` endpoint."""

import logging
from enum import StrEnum

from pydantic import ValidationError
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.cdr.core.config import get_settings
from app.cdr.db.session import get_engine
from app.cdr.security.db_audit import audit_database_security

logger = logging.getLogger(__name__)


class DatabaseStatus(StrEnum):
    OK = "ok"
    NOT_CONFIGURED = "not_configured"
    UNREACHABLE = "unreachable"
    INSECURE_ROLE = "insecure_role"


def check_database() -> DatabaseStatus:
    """Open a connection, run a trivial query and confirm the connected role is not a
    superuser. Failure reasons are logged server-side only; callers should not expose
    them to clients."""
    try:
        engine = get_engine()
    except ValidationError as exc:
        logger.error(
            "Database settings are invalid or incomplete: %s",
            ", ".join(str(err["loc"][0]).upper() for err in exc.errors() if err["loc"]),
        )
        return DatabaseStatus.NOT_CONFIGURED

    enforce_ownership = get_settings().app_env == "production"
    try:
        with engine.connect() as connection:
            is_superuser = connection.execute(
                text("SELECT current_setting('is_superuser')")
            ).scalar_one()
            findings = audit_database_security(connection) if enforce_ownership else []
    except SQLAlchemyError as exc:
        logger.warning("Database health check failed: %s", exc.__class__.__name__)
        logger.debug("Database health check error detail", exc_info=exc)
        return DatabaseStatus.UNREACHABLE

    if is_superuser == "on":
        logger.error("Application is connected as a PostgreSQL superuser; refusing.")
        return DatabaseStatus.INSECURE_ROLE
    if findings:
        # In production the app role must not be able to bypass evidence protection.
        logger.error("Insecure database privileges: %s", "; ".join(findings))
        return DatabaseStatus.INSECURE_ROLE

    return DatabaseStatus.OK
