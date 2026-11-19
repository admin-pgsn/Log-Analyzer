"""Starts, watches and stops the CDR sidecars (backend/cdr/runner) from inside this application.

One thread: prepare the databases (provision.py, idempotent), start the three APIs on 127.0.0.1, and restart one that dies.
Nothing here is needed by the rest of the application: when a sidecar is down the CDR pages say so and everything else works.
"""

import logging
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from app.cdr_host.keys import master_secret
from app.core.config import Settings

log = logging.getLogger("cdr.supervisor")

# Separate processes. The import service (D1) no longer is one: it runs inside this application (app/cdr).
SERVICES = ("d2", "d3")


def port_of(settings: Settings, name: str) -> int:
    return {"d2": settings.cdr_d2_port, "d3": settings.cdr_d3_port}[name]


def is_listening(port: int) -> bool:
    with socket.socket() as sock:
        sock.settimeout(0.4)
        return sock.connect_ex(("127.0.0.1", port)) == 0


def sidecar_env(settings: Settings) -> dict[str, str]:
    """The only configuration the sidecars get (see backend/cdr/README.md). Database passwords are derived from CDR_SECRET."""
    return {
        # The superuser of the database server: used by provision.py only, never by the APIs.
        "CDR_DB_HOST": settings.cdr_db_host or settings.postgres_host,
        "CDR_DB_PORT": str(settings.cdr_db_port or settings.postgres_port),
        "CDR_DB_ADMIN_USER": settings.cdr_db_admin_user or settings.postgres_user,
        "CDR_DB_ADMIN_PASSWORD": (settings.cdr_db_admin_password or settings.postgres_password).get_secret_value(),
        "CDR_SECRET": master_secret(settings),
        "CDR_DATA_DIR": str(settings.cdr_root_data),
        "CDR_PROFILE": settings.cdr_profile,
        "CDR_D2_PORT": str(settings.cdr_d2_port),
        "CDR_D3_PORT": str(settings.cdr_d3_port),
        "CDR_D3_TOKEN_PORT": str(settings.cdr_d3_token_port),
    }


class CdrSupervisor:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.procs: dict[str, subprocess.Popen] = {}
        self.ready = False  # databases provisioned
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._logs: dict[str, object] = {}

    # --- paths -------------------------------------------------------------------------------------------------
    @property
    def runner_dir(self) -> Path:
        return self.settings.cdr_dir / "runner"

    @property
    def python(self) -> str:
        return self.settings.cdr_python or sys.executable

    def available(self) -> bool:
        return (self.runner_dir / "provision.py").is_file()

    # --- lifecycle ---------------------------------------------------------------------------------------------
    def start(self) -> None:
        if not self.available():
            log.warning("CDR runner not found in %s: CDR Analysis stays unavailable", self.runner_dir)
            self.error = "The CDR services are not installed on this server."
            return
        self._thread = threading.Thread(target=self._run, name="cdr-supervisor", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.terminate()
        deadline = time.monotonic() + 8
        for proc in self.procs.values():
            try:
                proc.wait(timeout=max(0.1, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
        for handle in self._logs.values():
            try:
                handle.close()  # type: ignore[attr-defined]
            except OSError:
                pass

    def status(self) -> dict:
        return {
            "provisioned": self.ready,
            "error": self.error,
            "services": {name: is_listening(port_of(self.settings, name)) for name in SERVICES},
        }

    # --- worker thread -----------------------------------------------------------------------------------------
    def _env(self) -> dict[str, str]:
        env = {**os.environ, **sidecar_env(self.settings), "PYTHONUNBUFFERED": "1"}
        # The sidecars have their own `app` packages: they must not see this application's search path or settings.
        for key in ("PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(key, None)
        return env

    def _log_handle(self, name: str):
        log_dir = self.settings.cdr_root_data / "logs"
        log_dir.mkdir(parents=True, exist_ok=True)
        handle = open(log_dir / f"{name}.log", "ab")  # noqa: SIM115 - closed in stop()
        self._logs[name] = handle
        return handle

    def _provision(self) -> bool:
        self.settings.cdr_root_data.mkdir(parents=True, exist_ok=True)
        # The database may still be starting, or another process may be provisioning: retry with a growing pause.
        for attempt in range(1, 7):
            if self._stop.is_set():
                return False
            try:
                result = subprocess.run(
                    [self.python, str(self.runner_dir / "provision.py")],
                    env=self._env(), capture_output=True, text=True, timeout=900, check=False,
                )
            except (OSError, subprocess.TimeoutExpired) as error:
                self.error = f"provisioning could not run: {error}"[:300]
                log.error("CDR provisioning could not run (attempt %d): %s", attempt, error)
                self._stop.wait(10 * attempt)
                continue
            if result.returncode == 0:
                for line in (result.stdout or "").splitlines():
                    log.info("cdr provision: %s", line)
                return True
            lines = (result.stderr or result.stdout or "provisioning failed").strip().splitlines()
            self.error = (lines[-1] if lines else "provisioning failed")[:300]
            log.error("CDR provisioning failed (attempt %d): %s", attempt, self.error)
            self._stop.wait(10 * attempt)
        return False

    def _spawn(self, name: str) -> None:
        port = port_of(self.settings, name)
        if is_listening(port):
            log.warning("cdr %s: port %d already in use, left alone", name, port)
            return
        flags = 0
        if os.name == "nt":
            flags = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
        handle = self._log_handle(name)
        self.procs[name] = subprocess.Popen(
            [self.python, str(self.runner_dir / f"run_{name}.py")],
            cwd=str(self.runner_dir), env=self._env(), stdout=handle, stderr=handle, stdin=subprocess.DEVNULL, creationflags=flags,
        )
        log.info("cdr %s started (pid %d) on 127.0.0.1:%d", name, self.procs[name].pid, port)

    def _run(self) -> None:
        if not self._provision():
            return
        self.ready = True
        self.error = None
        for name in SERVICES:
            self._spawn(name)
        backoff = {name: 5.0 for name in SERVICES}
        while not self._stop.wait(5):
            for name in SERVICES:
                proc = self.procs.get(name)
                if proc is not None and proc.poll() is not None:
                    log.error("cdr %s exited with code %s; restarting in %.0fs", name, proc.returncode, backoff[name])
                    if self._stop.wait(backoff[name]):
                        return
                    backoff[name] = min(backoff[name] * 2, 120.0)
                    self._spawn(name)
