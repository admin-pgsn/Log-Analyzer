"""Log redaction of identifier-like digit runs (Step 7, Stage 7.6).

D3 code must never log identifiers. As a second line of defence, ``install_log_redaction``
(called by ``create_app``) replaces every run of 7 or more consecutive digits (phone
numbers, IMEIs, IMSIs, account numbers) with ``[REDACTED]`` in:

* the formatted message of every log record (message and arguments, all loggers), via the
  log record factory;
* formatted exception text (tracebacks) of every record;
* string ``extra`` fields, via ``RedactionFilter`` on the root logger's handlers.

Side effect: other long digit runs (e.g. compact timestamps) are redacted too; this is
accepted (decision D-09 also keeps identifiers out of URLs).
"""

from __future__ import annotations

import logging
import re
import threading

REDACTED = "[REDACTED]"
# 7+ digits not glued to letters, digits or "-": identifiers are redacted, while event ids
# (UUIDs such as 6f79c919-2934-...) and hex hashes that operators search for stay intact.
_DIGIT_RUN = re.compile(r"(?<![0-9A-Za-z-])\d{7,}(?![0-9A-Za-z-])")
_STANDARD_ATTRS = frozenset(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message",
    "asctime",
}
_lock = threading.Lock()


def redact(text: str) -> str:
    return _DIGIT_RUN.sub(REDACTED, text)


def _redact_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:  # noqa: BLE001 - a broken format string must not break logging
        message = str(record.msg)
    record.msg = redact(message)
    record.args = None
    if record.exc_info and not record.exc_text:
        record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
    elif record.exc_text:
        record.exc_text = redact(record.exc_text)
    if record.stack_info:
        record.stack_info = redact(record.stack_info)


_SCOPE: tuple[str, ...] | None = None  # logger-name prefixes the redaction applies to; None = every logger


def _in_scope(name: str) -> bool:
    return _SCOPE is None or name.startswith(_SCOPE)


class RedactionFilter(logging.Filter):
    """Redacts message, exception text and string ``extra`` fields of a record."""

    def filter(self, record: logging.LogRecord) -> bool:
        if not _in_scope(record.name):
            return True
        _redact_record(record)
        for key, value in list(record.__dict__.items()):
            if key not in _STANDARD_ATTRS and isinstance(value, str):
                setattr(record, key, redact(value))
        return True


def install_log_redaction(scope: tuple[str, ...] | None = None) -> None:
    """Install the redacting record factory and root-handler filter (idempotent).

    `scope`: only records of loggers whose name starts with one of these prefixes are redacted. The location part used to be a
    process of its own, where "every logger" meant its own logs; in the shared application it would change every other part's logs
    (any 7-digit number), so the application scopes it to the CDR loggers. None = every logger (the original behaviour)."""
    global _SCOPE
    with _lock:
        if scope is not None:
            _SCOPE = tuple(scope)
        if not log_redaction_installed():
            previous = logging.getLogRecordFactory()

            def factory(*args, **kwargs) -> logging.LogRecord:
                record = previous(*args, **kwargs)
                if _in_scope(record.name):
                    _redact_record(record)
                return record

            factory.__d3_redaction__ = True  # type: ignore[attr-defined]
            logging.setLogRecordFactory(factory)
        for handler in logging.getLogger().handlers:
            if not any(isinstance(f, RedactionFilter) for f in handler.filters):
                handler.addFilter(RedactionFilter())


def log_redaction_installed() -> bool:
    return getattr(logging.getLogRecordFactory(), "__d3_redaction__", False)
