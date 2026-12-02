"""CDR location & reports (D3) inside the main application: its URL rules, the credential it gets, and that nothing is built early.

D3 used to be a separate process, with a second loopback app that issued its tokens, behind a forwarding proxy. It is mounted in this
application now (app/cdr/main.py at /api/cdr) and its token is minted in-process from the CDR session (app/cdr/core/location_host.py).
No database is used here.
"""

import logging

import pytest
from fastapi.testclient import TestClient

from app.cdr.core import location_host
from app.cdr.security.context import RequestCredentials
from app.cdr_host.session import COOKIE_NAME, make_session
from app.core.config import get_settings


def _cookie(case_id="CASE-001", username="analyst1", role="investigator") -> str:
    return make_session(get_settings(), username=username, role=role, case_id=case_id)[0]


def _open(client, **kw):
    client.cookies.set(COOKIE_NAME, _cookie(**kw))
    return client


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """A data folder of its own and a host that has not been built yet (the key ring and registry live there)."""
    from app.cdr.core import config as import_config

    monkeypatch.setattr(get_settings(), "cdr_data_dir", tmp_path)
    monkeypatch.setattr(location_host, "host", location_host.LocationHost())
    import_config.get_settings.cache_clear()  # the import part's cached settings must not keep this test's folder
    yield tmp_path
    import_config.get_settings.cache_clear()


@pytest.fixture
def client(data_dir):
    from app.main import app

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


class TestNothingIsBuiltEarly:
    def test_no_file_until_the_first_request_that_reaches_the_part(self, client, data_dir):
        assert not (data_dir / "d3-dev-keyring.json").exists()
        _open(client)
        assert client.get("/api/cdr/d3/health").status_code == 200
        assert (data_dir / "d3-dev-keyring.json").exists() and (data_dir / "d3-store").is_dir()

    def test_a_request_the_part_refuses_before_it_runs_builds_nothing(self, client, data_dir):
        _open(client, case_id="CASE-001")
        assert client.get("/api/cdr/cases/CASE-002/towers").status_code == 403
        assert client.get("/api/cdr/secret-thing").status_code == 404
        assert not (data_dir / "d3-dev-keyring.json").exists()

    def test_the_key_ring_is_kept_across_restarts(self, client, data_dir):
        _open(client)
        client.get("/api/cdr/d3/health")
        ring = (data_dir / "d3-dev-keyring.json").read_text()
        location_host.host = location_host.LocationHost()  # a restart: a new host reads the same file
        client.get("/api/cdr/d3/health")
        assert (data_dir / "d3-dev-keyring.json").read_text() == ring


class TestUrlRules:
    def test_no_session_is_401(self, client):
        assert client.get("/api/cdr/d3/health").status_code == 401
        assert client.get("/api/cdr/cases/CASE-001/towers").status_code == 401

    def test_the_case_in_the_url_must_be_the_open_case(self, client):
        _open(client, case_id="CASE-001")
        assert client.get("/api/cdr/cases/CASE-002/timeline").status_code == 403
        assert client.get("/api/cdr/cases/CASE-002/timeline?case_id=CASE-001").status_code == 403

    def test_a_case_in_the_query_or_body_must_be_the_open_case(self, client):
        _open(client, case_id="CASE-001")
        assert client.get("/api/cdr/cases/CASE-001/timeline?case_id=CASE-002").status_code == 403
        assert client.post("/api/cdr/cases/CASE-001/x", json={"a": {"case_id": "CASE-002"}}).status_code == 403

    def test_only_the_known_roots_exist(self, client):
        _open(client)
        for path in ("secret-thing", "docs", "openapi.json", "anything"):
            assert client.get(f"/api/cdr/{path}").status_code == 404

    @pytest.mark.parametrize("bad", ["%2e%2e/secret", "a%5Cb", "a%00b"])
    def test_path_tricks_are_refused(self, client, bad):
        _open(client)
        assert client.get(f"/api/cdr/d3/{bad}").status_code == 400

    def test_a_viewer_is_not_stopped_in_front_of_the_part(self, client):
        """No read-only rule in front of D3: some of its POSTs only read, and its own token (role viewer) decides what is allowed."""
        _open(client, role="viewer")
        r = client.post("/api/cdr/cases/CASE-001/x", json={})
        assert "read-only in CDR Analysis" not in r.text  # D3 itself answers (404/403), not the session middleware

    def test_the_session_routes_still_win_over_the_mount(self, client):
        assert client.get("/api/cdr/shell/session").status_code == 401  # the session router's own answer, not D3's 404
        assert client.get("/api/cdr/proxy/d2-root/api/profile").status_code == 401


class TestTheCredential:
    @pytest.fixture
    def built(self, client, data_dir):
        _open(client)
        assert client.get("/api/cdr/d3/health").status_code == 200  # builds the host
        return location_host.host

    @pytest.mark.parametrize("role,tag", [("viewer", "viewer"), ("analyst", "analyst"), ("investigator", "importer"),
                                          ("administrator", "releaser")])
    def test_roles_map_to_the_parts_tags_and_the_token_names_user_and_case(self, built, role, tag):
        claims = {"sub": f"u-{role}", "case_id": f"CASE-{role}", "role": role}
        token = built.token_for(claims)
        principal = built.identity.authenticate(RequestCredentials(authorization=f"Bearer {token}"), timeout_seconds=1)
        assert built.registry.get(principal.subject_id) == (tag, f"CASE-{role}")
        assert f"u-{role}" in principal.subject_id

    def test_the_browsers_own_authorization_header_is_replaced(self, built):
        scope = {"type": "http", "path": "/api/cdr/d3/health", "root_path": "/api/cdr", "app": object(),
                 "headers": [(b"authorization", b"Bearer attacker"), (b"x-other", b"keep")]}
        location_host.host.ensure_ready = lambda app: None  # already built
        location_host.gate(scope, {"sub": "meera", "case_id": "CASE-001", "role": "analyst"})
        auth = [v for k, v in scope["headers"] if k == b"authorization"]
        assert len(auth) == 1 and auth[0] != b"Bearer attacker" and auth[0].startswith(b"Bearer ")
        assert (b"x-other", b"keep") in scope["headers"]

    def test_a_fresh_token_for_every_call_is_valid_for_the_same_subject(self, built):
        claims = {"sub": "meera", "case_id": "CASE-001", "role": "analyst"}
        a, b = built.token_for(claims), built.token_for(claims)
        subjects = {built.identity.authenticate(RequestCredentials(authorization=f"Bearer {t}"), timeout_seconds=1).subject_id for t in (a, b)}
        assert len(subjects) == 1


class TestSettingsAndLogs:
    def test_the_parts_settings_come_from_the_application(self):
        s = location_host.build_settings(get_settings())
        assert s.api_prefix == "" and not s.is_production
        assert "cdr_it_reader" in s.d1_database_url.get_secret_value()
        assert "cdr_it_audit_r" in s.audit_database_url.get_secret_value()
        assert s.custody_read_enabled and s.d1_view_enabled and s.audit_read_enabled

    def test_identifiers_are_redacted_in_cdr_logs_only(self, caplog):
        caplog.set_level(logging.INFO)
        logging.getLogger("cdr.location").info("number 919810012345 seen")
        logging.getLogger("somebody.else").info("order 919810012345 shipped")
        by_logger = {r.name: r.getMessage() for r in caplog.records}
        assert by_logger["cdr.location"] == "number [REDACTED] seen"
        assert by_logger["somebody.else"] == "order 919810012345 shipped"  # the rest of the application is not touched
