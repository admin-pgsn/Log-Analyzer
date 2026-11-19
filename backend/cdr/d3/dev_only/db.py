"""DEV-ONLY database helpers."""

from __future__ import annotations

ALLOWED_ENVIRONMENTS = frozenset({"development", "test"})


class DevMigrationRefused(RuntimeError):
    pass


def assert_dev_migrations_allowed(environment: str | None) -> None:
    """DEV-ONLY migrations run only when the environment is explicitly development or test."""
    if environment not in ALLOWED_ENVIRONMENTS:
        raise DevMigrationRefused(
            f"DEV-ONLY migrations refused for D3_ENVIRONMENT={environment!r}; "
            f"allowed: {sorted(ALLOWED_ENVIRONMENTS)}"
        )
