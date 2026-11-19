"""Run the D2 search/analytics API on 127.0.0.1:$CDR_D2_PORT (replaces serve_d2.py of the reference stack).

CDR_SOURCE=c01_view: reads D1's read-only contract view (login cdr_it_d2) and writes audit events and number
labels to the shared audit database (login cdr_it_audit_w), never to D1 tables. AUTH_MODE=development: the
analyst identity is the X-Analyst-Id header, which the host proxy sets from the session (never browser-supplied).
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

port = common.int_env("CDR_D2_PORT")
prof = common.profile()
os.environ.update({
    "DB_HOST": common.db_host(), "DB_PORT": str(common.db_port()), "DB_NAME": common.db_name("d1"),
    "DB_USER": "cdr_it_d2", "DB_PASSWORD": common.role_password("cdr_it_d2"),
    "CDR_SOURCE": "c01_view", "AUTH_MODE": "development",
    "AUDIT_DB_NAME": common.db_name("audit"), "AUDIT_DB_USER": "cdr_it_audit_w",
    # One database for all: D2's check that the audit store is not the CDR data's store compares these schemas too.
    "DB_SCHEMA": common.schema("d1"), "AUDIT_DB_SCHEMA": common.schema("audit"),
    "AUDIT_DB_PASSWORD": common.role_password("cdr_it_audit_w"),
    # The host proxy is the only caller (same origin): no CORS origins.
    "CORS_ORIGINS": os.environ.get("CORS_ORIGINS", ""),
    # Pooled connections, as in the reference stack (a page makes 5-10 API calls at once).
    "DB_POOL_MAX": os.environ.get("DB_POOL_MAX", "16"), "DB_POOL_MIN": os.environ.get("DB_POOL_MIN", "6"),
    "CDR_ACTIVE_MSISDN_RULE": prof["msisdn_rule"],
    "PGSSLMODE": common.sslmode(),  # libpq default for D2's psycopg connections (D2 has no sslmode setting of its own)
})
os.environ.pop("DEV_ALLOWED_CASES", None)  # empty = all cases; the host proxy enforces case access
os.environ.pop("DISPLAY_TIMEZONE", None)
os.environ.pop("SOURCE_TIMEZONE", None)  # D2 refuses to start when it is set
common.prepare_child(common.D2_DIR)

import uvicorn  # noqa: E402

from app.main import app  # noqa: E402

if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", timeout_keep_alive=75)
