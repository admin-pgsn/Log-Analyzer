"""Background processing of imports, so a large upload does not hold the web request (and its timeout) open.

``POST /imports/{id}/process?background=true`` and ``POST /source-files/{id}/process?background=true`` put the work in this queue and
answer at once (202). The work itself is the same code as the synchronous call (``process_import`` / ``process_source_file``), run by a
small pool of worker threads of this application, each with its own database session. Without ``background`` nothing changes.

* Bounded: at most ``import_workers`` jobs run at once (the rest wait in the queue).
* One case at a time: each case has its own line; its jobs run one after another (processing is serialised per case anyway, so
  duplicate detection sees every earlier file) and a waiting case holds no worker; different cases run side by side.
* Safe to lose: a file is processed in ONE transaction, committed at its end. If the application stops during a job, the transaction
  is rolled back and the file is still ``received`` (or ``failed``), so it can simply be processed again. Nothing half-imported.
* The state of a queued or running job is kept in memory only (``state``); it is shown to the screens as ``background_job`` so they
  keep polling. This assumes ONE application process (the container runs a single uvicorn process).
"""

from __future__ import annotations

import logging
import threading
import uuid
from collections import defaultdict, deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

from app.cdr.core.config import get_settings
from app.cdr.db.session import get_sessionmaker
from app.cdr.parsers.base_parser import ParseOptions
from app.cdr.security.auth import Principal
from app.cdr.services.evidence_service import get_evidence_store
from app.cdr.services.import_service import ProcessingConflict, process_import, process_source_file, refresh_batch_summary
from app.cdr.services.mapping_service import FieldMapping
from app.cdr.services.validation_service import RowRules

logger = logging.getLogger("cdr.import_queue")

QUEUED = "queued"
RUNNING = "running"


@dataclass(frozen=True)
class Task:
    """One piece of work: a whole import (``source_file_id`` None) or one of its files, with its own options."""

    options: ParseOptions
    mapping: FieldMapping
    rules: RowRules
    source_file_id: uuid.UUID | None = None


_lock = threading.Lock()
_executor: ThreadPoolExecutor | None = None
_state: dict[uuid.UUID, str] = {}  # import id -> QUEUED | RUNNING
_pending: dict[uuid.UUID, int] = defaultdict(int)  # import id -> jobs not finished yet
_lines: dict[str, deque] = defaultdict(deque)  # case id -> jobs waiting, oldest first
_active_cases: set[str] = set()  # cases with a worker draining their line


def _pool() -> ThreadPoolExecutor:
    global _executor
    with _lock:
        if _executor is None:
            _executor = ThreadPoolExecutor(max_workers=get_settings().import_workers, thread_name_prefix="cdr-import")
        return _executor


def state(import_id: uuid.UUID) -> str | None:
    """``queued`` / ``running`` while work of this import is waiting or in progress here, else None."""
    with _lock:
        return _state.get(import_id)


def submit(import_id: uuid.UUID, case_id: str, tasks: list[Task], principal: Principal | None) -> None:
    """Queue the tasks of one import (run in the given order). Each case has its own line, so its jobs run one after the other
    and a case that is waiting never holds a worker; different cases run side by side up to ``import_workers``."""
    if not tasks:
        return
    with _lock:
        _state[import_id] = _state.get(import_id) or QUEUED
        _pending[import_id] += 1
        _lines[case_id].append((import_id, list(tasks), principal))
        start_worker = case_id not in _active_cases
        if start_worker:
            _active_cases.add(case_id)
    if start_worker:
        _pool().submit(_drain, case_id)


def _drain(case_id: str) -> None:
    """Run the waiting jobs of one case, oldest first, until its line is empty."""
    while True:
        with _lock:
            line = _lines.get(case_id)
            if not line:
                _lines.pop(case_id, None)
                _active_cases.discard(case_id)
                return
            import_id, tasks, principal = line.popleft()
            _state[import_id] = RUNNING
        try:
            _run(import_id, tasks, principal)
        finally:
            with _lock:
                _pending[import_id] -= 1
                if _pending[import_id] <= 0:
                    _pending.pop(import_id, None)
                    _state.pop(import_id, None)
                else:
                    _state[import_id] = QUEUED


def _run(import_id: uuid.UUID, tasks: list[Task], principal: Principal | None) -> None:
    settings = get_settings()
    store = get_evidence_store()
    session = get_sessionmaker()()
    try:
        for task in tasks:
            try:
                if task.source_file_id is None:
                    process_import(session, store, settings, import_id, task.options, task.mapping, principal, task.rules)
                else:
                    process_source_file(session, store, settings, task.source_file_id, task.options, task.mapping,
                                        principal=principal, rules=task.rules)
            except ProcessingConflict as exc:  # busy / already processed: the import's summary tells the rest
                logger.info("Background import %s: skipped (%s: %s)", import_id, exc.code, exc.message)
            except Exception:  # noqa: BLE001 - a failing file must not stop the next one; its own status records it
                logger.exception("Background import %s: a task failed", import_id)
                session.rollback()
        try:  # the batch status after the last task (the per-file route does not refresh it)
            refresh_batch_summary(session, import_id)
            session.commit()
        except Exception:  # noqa: BLE001
            logger.exception("Background import %s: could not refresh the summary", import_id)
            session.rollback()
    except Exception:  # noqa: BLE001
        logger.exception("Background import %s failed", import_id)
    finally:
        session.close()
