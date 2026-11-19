"""Run the D3 location API on 127.0.0.1:$CDR_D3_PORT plus the loopback token endpoint on $CDR_D3_TOKEN_PORT
(replaces serve_d3.py of the reference stack).

Wiring as in serve_d3.py: CDR records and custody/evidence from D1's read-only contract views (login cdr_it_reader),
D3 data in the D3 database (login d3_app), D2 audit events read from the shared audit store (login cdr_it_audit_r).
The DEV-ONLY sample identity provider and sample policy adapters are the only auth adapters that exist for D3;
the policy / case access are DYNAMIC here (cdr_support.dynamic_access): the host asks for a token per
(user, case, role) and D3 grants exactly that role's operations on exactly that case.

Token endpoint (separate tiny app, because D3 refuses routes without a security declaration):
    POST http://127.0.0.1:$CDR_D3_TOKEN_PORT/__it/token
    header  x-it-internal: derive("internal")
    body    {"user": "<username>", "case": "<case id>", "role": "analyst|importer|releaser|viewer"}
    ->      {"token": "<SAMPLE token>"}
Registered subjects are kept in $CDR_DATA_DIR/d3-subjects.jsonl (no credentials in it).
The SAMPLE identity key ring is stored in $CDR_DATA_DIR/d3-dev-keyring.json (created on first start, then reused,
so reports/files stored earlier stay readable and tokens survive a restart of this process).
"""
import hmac
import json
import os
import sys
import tempfile
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

port = common.int_env("CDR_D3_PORT")
token_port = common.int_env("CDR_D3_TOKEN_PORT")
internal_key = common.derive("internal")
os.environ["D3_TOWER_PROFILE"] = common.profile()["d3_tower_profile"]  # nepal | india
data = common.data_dir()
common.prepare_child(common.D3_DIR)

import uvicorn  # noqa: E402
from fastapi import FastAPI, Request  # noqa: E402
from fastapi.responses import JSONResponse  # noqa: E402
from pydantic import SecretStr  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402

from app.integrations.gateway import IntegrationGateway  # noqa: E402
from app.intake.service import UploadIntake  # noqa: E402
from app.main import create_app  # noqa: E402
from app.runtime import AppRuntime, RuntimeProvider  # noqa: E402
from app.security.runtime import SecurityServices  # noqa: E402
from app.services.tower_import import TowerImportService  # noqa: E402
from app.storage.file_store import FileStore  # noqa: E402
from cdr_support.dynamic_access import (  # noqa: E402
    DynamicCaseAccessService,
    DynamicPolicyAuthorizationService,
    Registry,
)
from cdr_support.helpers import make_policy, make_settings  # noqa: E402
from dev_only.adapters.identity import SampleTokenIdentityProvider  # noqa: E402
from dev_only.adapters.keys import generate_keyring, provider_from_keyring  # noqa: E402
from dev_only.adapters.scanner import MarkerScanner  # noqa: E402

d1_url = common.pg_url("cdr_it_reader", common.db_name("d1"))
d3_url = common.pg_url("d3_app", common.db_name("d3"), "postgresql+psycopg")
audit_url = common.pg_url("cdr_it_audit_r", common.db_name("audit"))
settings = make_settings(cdr_record_source="dev1_db_view", d1_view_enabled=True, d1_database_url=SecretStr(d1_url),
                         audit_query="shared_audit_query_api", audit_read_enabled=True,
                         audit_database_url=SecretStr(audit_url),
                         custody_query="dev1_custody_view", evidence_source="dev1_db_view",
                         custody_read_enabled=True, custody_database_url=SecretStr(d1_url))
sessions = sessionmaker(bind=create_engine(d3_url), expire_on_commit=False)

# DEV-ONLY SAMPLE keyring, kept in the data folder so that reports and files stored by an earlier run can still be read
# after a restart (a new keyring at every start made every earlier report fail its integrity check). Delete the file to
# start with a new keyring (everything stored under the old one then becomes unreadable).
KEYRING_FILE = data / "d3-dev-keyring.json"


def load_or_create_keyring() -> dict:
    if KEYRING_FILE.exists():
        return json.loads(KEYRING_FILE.read_text(encoding="utf-8"))
    ring = generate_keyring()
    fd, tmp = tempfile.mkstemp(dir=data, prefix=".d3-keyring-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(ring, handle)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    try:
        os.link(tmp, KEYRING_FILE)  # atomic create-if-absent: a concurrent starter's file wins, both then read the same ring
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)
    return json.loads(KEYRING_FILE.read_text(encoding="utf-8"))


kp = provider_from_keyring(load_or_create_keyring())
store_dir = data / "d3-store"
store_dir.mkdir(parents=True, exist_ok=True)
store = FileStore(sessions, kp, store_dir, chunk_bytes=4096, max_bytes=5_000_000)
intake = UploadIntake(store, MarkerScanner(), make_policy(csv_max=5_000_000))
rt = AppRuntime(settings=settings, sessions=sessions, store=store, intake=intake,
                gateway=IntegrationGateway(settings, key_provider=kp), tower_import=TowerImportService(store, intake))
app = create_app(settings)

registry = Registry(data / "d3-subjects.jsonl")  # subject -> (role tag, case); survives restarts
# The identity provider signs with the persisted key ring (the reference stack used the per-process one).
identity = SampleTokenIdentityProvider(kp, audience=settings.security_audience)
app.state.security = SecurityServices(settings, identity=identity,
                                      authorization=DynamicPolicyAuthorizationService(registry),
                                      case_access=DynamicCaseAccessService(registry),
                                      auditor=getattr(app.state.security, "auditor", None))
app.state.runtime = RuntimeProvider(settings, runtime=rt)

# D3 refuses to start with a route that has no security declaration, so the token endpoint is NOT added to the D3 app:
# it is a separate tiny app on its own loopback port.
token_app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)


@token_app.post("/__it/token")
async def issue_token(request: Request):
    key = request.headers.get("x-it-internal", "")
    host = request.client.host if request.client else ""
    if host not in ("127.0.0.1", "::1") or not hmac.compare_digest(key.encode(), internal_key.encode()):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise ValueError("body must be a JSON object")
        subject = registry.register(body.get("user"), body.get("case"), body.get("role"))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return {"token": identity.issue(subject)}


if __name__ == "__main__":
    threading.Thread(target=uvicorn.run, args=(token_app,),
                     kwargs={"host": "127.0.0.1", "port": token_port, "log_level": "warning"}, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning")
