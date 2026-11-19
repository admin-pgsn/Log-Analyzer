"""Run the D1 import API on 127.0.0.1:$CDR_D1_PORT (replaces serve_d1.py of the reference stack).

    python backend/cdr/runner/run_d1.py          (provision.py must have run before)

All configuration comes from the environment (see common.py); credentials are derived from CDR_SECRET.
The reference `tests.db_guard` is NOT installed: it only protects other databases on a developer PC and
needs the D1 test package; `cdr.test_database_guard` is read by no application code path.
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

env = common.d1_env()
port = common.int_env("CDR_D1_PORT")
os.environ.update(env)
# Tunables of the reference stack (the host may override them by setting the variables first).
os.environ.setdefault("DB_CONNECT_TIMEOUT", "15")
for key in ("AUTH_JWT_KEY_FILE",):
    os.environ.pop(key, None)
data = common.data_dir()
(data / "d1-evidence").mkdir(parents=True, exist_ok=True)
(data / "d1-spool").mkdir(parents=True, exist_ok=True)
common.prepare_child(common.D1_DIR)

import uvicorn  # noqa: E402

from app.main import create_app  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(create_app(), host="127.0.0.1", port=port, log_level="warning")
