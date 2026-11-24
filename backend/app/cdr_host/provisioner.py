"""Prepares the CDR schemas for this application (app/cdr/provisioning), in the background, at start.

CDR Analysis runs inside this application now (import, search & analytics, location & reports: app/cdr), so there is nothing left to
start or watch: only the databases to prepare, once per start (the step is idempotent): roles, schemas, migrations, grants. The CDR
page says "CDR Analysis is starting" until it has finished. Nothing here is needed by the rest of the application: when the
preparation fails the CDR pages say so and everything else works.
"""

import logging
import os
import subprocess
import sys
import threading

from app.cdr_host.keys import master_secret
from app.core.config import Settings

log = logging.getLogger("cdr.provisioner")

# The names the screens know the parts by ("is CDR up?" reads this list): each counts as up once the preparation has finished.
PARTS = ("d1", "d2", "d3")


def provisioning_env(settings: Settings) -> dict[str, str]:
    """The only configuration the provisioning step gets (see app/cdr/provisioning/common.py). Database passwords derive from CDR_SECRET."""
    return {
        # The superuser of the database server: used by the provisioning step only, never by the CDR parts themselves.
        "CDR_DB_HOST": settings.cdr_db_host or settings.postgres_host,
        "CDR_DB_PORT": str(settings.cdr_db_port or settings.postgres_port),
        "CDR_DB_ADMIN_USER": settings.cdr_db_admin_user or settings.postgres_user,
        "CDR_DB_ADMIN_PASSWORD": (settings.cdr_db_admin_password or settings.postgres_password).get_secret_value(),
        "CDR_SECRET": master_secret(settings),
        "CDR_DATA_DIR": str(settings.cdr_root_data),
        "CDR_PROFILE": settings.cdr_profile,
    }


class CdrProvisioner:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.ready = False  # databases provisioned
        self.error: str | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    # --- lifecycle ---------------------------------------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="cdr-provisioner", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def status(self) -> dict:
        return {"provisioned": self.ready, "error": self.error, "services": {name: self.ready for name in PARTS}}

    # --- worker thread -----------------------------------------------------------------------------------------
    def _env(self) -> dict[str, str]:
        env = {**os.environ, **provisioning_env(self.settings), "PYTHONUNBUFFERED": "1"}
        # The provisioning step reads its own variables only: nothing of this application's search path or virtualenv may leak in.
        # Exception: KEEP_PYTHONPATH=1, for a deployment whose packages are found only through PYTHONPATH (a zip deployment to
        # Azure App Service, deploy/azure-zip): there PYTHONPATH holds the installed packages, not this application's own path.
        for key in ("VIRTUAL_ENV",) if os.environ.get("KEEP_PYTHONPATH") == "1" else ("PYTHONPATH", "VIRTUAL_ENV"):
            env.pop(key, None)
        return env

    def _provision(self) -> bool:
        self.settings.cdr_root_data.mkdir(parents=True, exist_ok=True)
        # The database may still be starting, or another process may be provisioning: retry with a growing pause.
        for attempt in range(1, 7):
            if self._stop.is_set():
                return False
            try:
                result = subprocess.run(
                    [sys.executable, "-m", "app.cdr.provisioning"],
                    env=self._env(), cwd=str(self.settings.backend_dir), capture_output=True, text=True, timeout=900, check=False,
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

    def _run(self) -> None:
        if not self._provision():
            return
        self.ready = True
        self.error = None
