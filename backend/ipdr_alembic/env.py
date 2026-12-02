"""Alembic environment.

* Connects as the **schema-owner** role (DB_OWNER_USER); the runtime app role never runs DDL.
* The database URL comes from app.ipdr.config (never from alembic.ini). Tests can inject a Settings
  object via ``config.attributes["ipdr_settings"]`` to migrate a scratch database.
* Migrations grant table privileges to the app role named in ``config.attributes["ipdr_app_role"]``.
"""
from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

from app.ipdr.config import ROLE_NAME_RE, get_settings
from app.ipdr.models import Base, include_object

config = context.config
if config.config_file_name is not None and not config.attributes.get("skip_logging_config"):
    fileConfig(config.config_file_name, disable_existing_loggers=False)

settings = config.attributes.get("ipdr_settings") or get_settings()
app_role = config.attributes.setdefault("ipdr_app_role", settings.DB_APP_USER)
if not ROLE_NAME_RE.fullmatch(app_role):
    raise RuntimeError(f"Invalid app role name for grants: {app_role!r}")

target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url = settings.owner_database_url().render_as_string(hide_password=False)
    context.configure(
        url=url, target_metadata=target_metadata, literal_binds=True, include_object=include_object
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    engine = create_engine(settings.owner_database_url(), poolclass=pool.NullPool)
    try:
        # The migrations' tables land in the first schema of the login's search_path (IPDR's own schema "ipdr"), so the version table is
        # kept there too. Looked up through the whole search_path, a new installation would find the MAIN application's
        # public.alembic_version (same database, another owner: "permission denied") before IPDR's own table exists.
        # Read on a connection of its own: a query on the migration's connection would begin a transaction that Alembic then leaves to
        # its owner, and nothing would be committed.
        with engine.connect() as probe:
            version_schema = probe.exec_driver_sql("select current_schema()").scalar()
        with engine.connect() as conn:
            _run(conn, version_schema)
    finally:
        engine.dispose()


def _run(connection, version_schema: str | None = None) -> None:
    # version_schema None: the default (a connection handed in by a test belongs to its caller, whose scratch database uses public).
    context.configure(connection=connection, target_metadata=target_metadata, include_object=include_object,
                      version_table_schema=version_schema)
    with context.begin_transaction():
        context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
