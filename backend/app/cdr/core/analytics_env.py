"""The configuration values of the search & analytics service.

The service used to read `DB_HOST`, `AUTH_MODE`, ... from the process environment, because it was a process of its own that the
launcher gave exactly those variables. It runs inside the main application now, whose environment is not its own: the same
names must not be read from there (another part of the application could hold a different `DB_HOST`).

`configure()` is called once at start-up with the values built from the main application's settings
(`values_from_application` in app/cdr/core/analytics_config.py). `getenv` and `require` then answer from those values only, with the
same signatures as `os.getenv` and `os.environ[...]`, so the service's code reads as it always did.
"""

from collections.abc import Mapping

_VALUES: dict[str, str] = {}


def configure(values: Mapping[str, str]) -> None:
    _VALUES.clear()
    _VALUES.update(values)


def getenv(name: str, default: str | None = None) -> str | None:
    return _VALUES.get(name, default)


def require(name: str) -> str:
    """Like `os.environ[name]`: KeyError when the value is not set."""
    return _VALUES[name]
