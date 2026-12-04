"""Alembic environment for the production Developer 3 schema ``cdr``."""

from __future__ import annotations

import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import create_engine, pool

import app.cdr.models  # noqa: F401  (registers all D3 models on Base.metadata)
from app.cdr.db.location_base import D3_SCHEMA, Base

config = context.config

if config.config_file_name and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)


def _database_url() -> str:
    url = config.attributes.get("database_url") or os.environ.get("D3_MIGRATION_DATABASE_URL")
    if not url:
        raise RuntimeError("Set D3_MIGRATION_DATABASE_URL (owner role) to run migrations")
    return url


def include_name(name, type_, parent_names) -> bool:  # noqa: ANN001
    # Only Developer 3's schema is managed here; other modules' schemas are never touched.
    if type_ == "schema":
        return name == D3_SCHEMA
    return True


# The owner role's default search_path starts with cdr. Migration connections pin it to
# public from the first connect, so cdr is always handled as a *named* schema (all D3 DDL
# is schema-qualified). Otherwise autogenerate treats cdr as the default schema and
# filters it out. Must be a connect option: SQLAlchemy caches the default schema per engine.
MIGRATION_CONNECT_ARGS = {"options": "-c search_path=public"}


def _run(connection) -> None:  # noqa: ANN001
    context.configure(
        connection=connection,
        target_metadata=Base.metadata,
        version_table="alembic_version_location",
        version_table_schema=D3_SCHEMA,
        include_schemas=True,
        include_name=include_name,
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connection = config.attributes.get("connection")
    if connection is not None:
        _run(connection)
        return
    engine = create_engine(
        _database_url(), poolclass=pool.NullPool, connect_args=MIGRATION_CONNECT_ARGS
    )
    with engine.connect() as conn:
        _run(conn)


if context.is_offline_mode():
    raise RuntimeError("Offline (SQL script) migrations are not supported for cdr")
run_migrations_online()
