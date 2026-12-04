"""Alembic migration environment.

Connection details come from `CDR_D1_*` environment variables (the provisioning step sets them,
app/cdr/provisioning/common.py `d1_env`), so credentials are never written to alembic.ini or to migration
files. This is the migration chain of the CDR import schema.
"""

from logging.config import fileConfig

from alembic import context
from sqlalchemy import text

import app.cdr.models  # noqa: F401  (registers models on Base.metadata for autogenerate)
from app.cdr.core.config import Settings
from app.cdr.db.base import Base
from app.cdr.db.session import build_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_settings() -> Settings:
    """Environment-driven settings (the running application builds its own from the main settings)."""
    return Settings()


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting (`alembic upgrade head --sql`)."""
    context.configure(
        url=get_settings().migration_database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        version_table="alembic_version_import",
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    settings = get_settings()
    # MIGRATION_DB_USER/PASSWORD (if set) instead of the application login (#18).
    engine = build_engine(settings, pooled=False, url=settings.migration_database_url)
    try:
        with engine.connect() as connection:
            if settings.migration_owner_role:
                # New objects must belong to the owner role, not to the login.
                connection.execute(
                    text("SELECT set_config('role', :role, false)"),
                    {"role": settings.migration_owner_role},
                )
                connection.commit()
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                version_table="alembic_version_import",  # the location chain has its own table in the same schema
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
