"""The location & reports part, wired into the main application.

This is what `backend/cdr/runner/run_d3.py` and its token endpoint used to do in a process of their own:

* the part's settings, from the main application's (records and custody from the import part's read-only contract views, the
  part's own data in its schema, audit events read from the audit store: three logins, three database URLs);
* the persisted DEV-ONLY key ring, the encrypted file store, the upload intake, the integration gateway, the tower import;
* the subject registry and the identity provider that sign the tokens the part's own security checks.

Everything is built LAZILY, on the first request that reaches the part (`ensure_ready`): importing the main application must not create
files or connect to anything. A failure is not cached (the next request tries again) and the request fails closed with a 503.

The part keeps its own security: a request carries a token for (user, case, role), and the part grants exactly that role's
operations on exactly that case. The session middleware (`gate`) mints that token from the CDR session; the browser never sees it.
The persisted key ring and subject registry are the same files as before (CDR data folder), so reports and files stored earlier stay
readable and registered subjects stay valid.
"""

import json
import logging
import os
import tempfile
import threading
from pathlib import Path

from fastapi import HTTPException
from pydantic import SecretStr
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.cdr.api.session_guard import forbidden, route_path
from app.cdr.core import deployment
from app.cdr.core.location_config import Settings
from app.cdr.core.location_helpers import make_policy, make_settings
from app.cdr.core.location_runtime import AppRuntime, RuntimeProvider
from app.cdr.domain import country_profile
from app.cdr.integrations.gateway import IntegrationGateway
from app.cdr.integrations.sample_adapters.identity import SampleTokenIdentityProvider
from app.cdr.integrations.sample_adapters.keys import generate_keyring, provider_from_keyring
from app.cdr.integrations.sample_adapters.scanner import MarkerScanner
from app.cdr.intake.service import UploadIntake
from app.cdr.security.dynamic_access import DynamicCaseAccessService, DynamicPolicyAuthorizationService, Registry
from app.cdr.security.runtime import SecurityServices
from app.cdr.services.tower_import import TowerImportService
from app.cdr.storage.file_store import FileStore
from app.cdr_host.session import d3_tag

logger = logging.getLogger("cdr.location")

# What a request may name first: "cases/<case>/...", or one of these roots (the forwarding proxy answered anything else with 404).
ROOTS = ("d3", "towers", "evidence")


def _url(app_settings, role: str, part: str, driver: str = "postgresql") -> str:
    """URL of one of the part's logins (passwords are hex, so no quoting is needed): app/cdr/provisioning/common.py pg_url. With one
    login for the whole application (KH_DB_USER) that login is used, with the search_path the part's own login has."""
    from urllib.parse import quote

    user, password = deployment.login(app_settings, role)
    options = deployment.pg_options(role)
    return (f"{driver}://{quote(user, safe='')}:{quote(password, safe='')}@{deployment.host(app_settings)}:"
            f"{deployment.port(app_settings)}/{deployment.database(app_settings, part)}?sslmode={deployment.sslmode()}"
            + (f"&options={quote(options, safe='')}" if options else ""))


def build_settings(app_settings) -> Settings:
    """The part's settings, from the main application's. Same wiring as the old launcher: the DEV-ONLY sample adapters for the
    ports that have no real adapter yet, records/custody/evidence from the import part's contract views (login cdr_it_reader),
    audit events from the audit store (login cdr_it_audit_r). The routes sit at the root of the part's own application: the main
    application mounts it at /api/cdr."""
    d1_url = _url(app_settings, "cdr_it_reader", "import")
    audit_url = _url(app_settings, "cdr_it_audit_r", "audit")
    return make_settings(
        api_prefix="",
        cdr_record_source="dev1_db_view", d1_view_enabled=True, d1_database_url=SecretStr(d1_url),
        audit_query="shared_audit_query_api", audit_read_enabled=True, audit_database_url=SecretStr(audit_url),
        custody_query="dev1_custody_view", evidence_source="dev1_db_view",
        custody_read_enabled=True, custody_database_url=SecretStr(d1_url),
    )


def load_or_create_keyring(data: Path) -> dict:
    """DEV-ONLY SAMPLE key ring, kept in the data folder so that reports and files stored by an earlier run can still be read after a
    restart (a new key ring at every start made every earlier report fail its integrity check). Delete the file to start with a new
    one (everything stored under the old one then becomes unreadable)."""
    keyring_file = data / "d3-dev-keyring.json"
    if keyring_file.exists():
        return json.loads(keyring_file.read_text(encoding="utf-8"))
    ring = generate_keyring()
    fd, tmp = tempfile.mkstemp(dir=data, prefix=".d3-keyring-")
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(ring, handle)
    if os.name != "nt":
        os.chmod(tmp, 0o600)
    try:
        os.link(tmp, keyring_file)  # atomic create-if-absent: a concurrent starter's file wins, both then read the same ring
    except FileExistsError:
        pass
    finally:
        os.unlink(tmp)
    return json.loads(keyring_file.read_text(encoding="utf-8"))


class LocationHost:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._ready = False
        self.registry: Registry | None = None
        self.identity: SampleTokenIdentityProvider | None = None

    def ensure_ready(self, app) -> None:
        """Builds the part's runtime and security services once and puts them in the application's state."""
        if self._ready:
            return
        with self._lock:
            if self._ready:
                return
            from app.core.config import get_settings as get_application_settings

            app_settings = get_application_settings()
            settings: Settings = app.state.settings
            country_profile.configure_default_profile(app_settings.cdr_profile)
            data = app_settings.cdr_root_data
            data.mkdir(parents=True, exist_ok=True)

            key_provider = provider_from_keyring(load_or_create_keyring(data))
            # pre_ping/recycle: a pooled connection the (Azure) server has closed while idle is replaced, not reused (a map 500).
            sessions = sessionmaker(bind=create_engine(_url(app_settings, "d3_app", "location", "postgresql+psycopg"),
                                                       pool_pre_ping=True, pool_recycle=1800),
                                    expire_on_commit=False)
            store_dir = data / "d3-store"
            store_dir.mkdir(parents=True, exist_ok=True)
            store = FileStore(sessions, key_provider, store_dir, chunk_bytes=4096, max_bytes=5_000_000)
            intake = UploadIntake(store, MarkerScanner(), make_policy(csv_max=5_000_000))
            runtime = AppRuntime(settings=settings, sessions=sessions, store=store, intake=intake,
                                 gateway=IntegrationGateway(settings, key_provider=key_provider),
                                 tower_import=TowerImportService(store, intake))

            registry = Registry(data / "d3-subjects.jsonl")  # subject -> (role tag, case); survives restarts
            identity = SampleTokenIdentityProvider(key_provider, audience=settings.security_audience)
            app.state.security = SecurityServices(
                settings, identity=identity,
                authorization=DynamicPolicyAuthorizationService(registry), case_access=DynamicCaseAccessService(registry),
                auditor=getattr(app.state.security, "auditor", None))
            app.state.runtime = RuntimeProvider(settings, runtime=runtime)
            self.registry, self.identity = registry, identity
            self._ready = True

    def token_for(self, claims: dict) -> str:
        """The token of this session's user for its one case and role (what the token endpoint used to answer)."""
        subject = self.registry.register(str(claims["sub"]), claims["case_id"], d3_tag(str(claims.get("role", "viewer"))))
        return self.identity.issue(subject)


host = LocationHost()


def gate(scope, claims: dict) -> None:
    """Runs in front of the location part (CdrSessionMiddleware `on_session`): its URL rules, then its credential.

    * the case in the URL of `cases/<case>/...` is the open case (the proxy refused anything else with 403); only `cases/...` and
      the roots `d3`, `towers`, `evidence` exist;
    * the part gets a token for (user, case, role) of the session in the Authorization header; whatever the browser sent is dropped.
    """
    segments = route_path(scope).split("/")
    if segments[0] == "cases":
        if len(segments) < 2 or segments[1] != claims["case_id"]:
            raise forbidden()
    elif segments[0] not in ROOTS:
        raise HTTPException(status_code=404, detail="Not found")
    try:
        host.ensure_ready(scope["app"])
        token = host.token_for(claims)
    except HTTPException:
        raise
    except Exception:  # any configuration or database problem fails closed
        logger.exception("CDR location part is not available")
        raise HTTPException(status_code=503, detail="The CDR location service is not available.") from None
    scope["headers"] = [(k, v) for k, v in scope["headers"] if k != b"authorization"] + [(b"authorization", f"Bearer {token}".encode())]
