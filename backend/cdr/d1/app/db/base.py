"""Declarative base shared by all ORM models.

The constraint naming convention gives Alembic stable, predictable names for
indexes and constraints so that migrations can be generated and reverted reliably.
"""

from sqlalchemy import MetaData
from sqlalchemy.orm import DeclarativeBase

# Index and unique names include every column (`column_0_N_name`) so that composite
# constraints sharing a first column (e.g. several `(case_id, ...)` indexes) get
# distinct names.
NAMING_CONVENTION = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


class Base(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
