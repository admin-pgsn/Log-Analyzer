"""CDR import (D1) inside the main application: who it thinks the caller is, and what is refused before it runs.

The import service used to be a separate process behind a forwarding proxy. It is mounted in this application now
(app/cdr/main.py at /api/cdr/proxy/d1); the checks that were in the proxy run in front of it (app/cdr/api/session_guard.py).
No database is used: the service's database session and case grants are replaced.
"""

import datetime as dt
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.cdr_host.session import COOKIE_NAME, make_session
from app.core.config import get_settings

D1 = "/api/cdr/proxy/d1"


def _open(client, case_id="CASE-001", username="analyst1", role="investigator"):
    cookie = make_session(get_settings(), username=username, role=role, case_id=case_id)[0]
    client.cookies.set(COOKIE_NAME, cookie)
    return client


@pytest.fixture
def client(monkeypatch):
    from app.cdr.db.session import get_db
    from app.main import app

    mounted = next(route.app for route in app.routes if getattr(route, "path", None) == D1)
    mounted.dependency_overrides[get_db] = lambda: MagicMock()
    monkeypatch.setattr("app.cdr.services.case_service.granted_case_ids", lambda session, subject: frozenset())
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    mounted.dependency_overrides.clear()


class TestCaller:
    def test_the_caller_is_the_session_analyst_with_only_the_open_case(self, client):
        _open(client, case_id="CASE-001", username="analyst1")
        # Whatever the browser claims in its own headers means nothing.
        r = client.get(f"{D1}/auth/me", headers={"Authorization": "Bearer attacker", "X-Analyst-Id": "evil"})
        assert r.status_code == 200
        body = r.json()
        assert body["subject"] == "analyst1" and body["authenticated"] is True
        assert body["case_ids"] == ["CASE-001"] and body["roles"] == [] and body["all_cases"] is False

    def test_no_session_is_401(self, client):
        assert client.get(f"{D1}/auth/me").status_code == 401

    def test_an_expired_session_is_401(self, client):
        settings = get_settings()
        cookie = make_session(settings, username="u", role="investigator", case_id="CASE-001")[0]
        import jwt
        claims = jwt.decode(cookie, settings.jwt_secret.get_secret_value(), algorithms=["HS256"])
        claims["exp"] = int((dt.datetime.now(dt.UTC) - dt.timedelta(minutes=5)).timestamp())
        client.cookies.set(COOKIE_NAME, jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS256"))
        assert client.get(f"{D1}/auth/me").status_code == 401

    def test_a_normal_login_token_is_not_a_cdr_session(self, client):
        import jwt

        now = dt.datetime.now(dt.UTC)
        login = jwt.encode({"sub": "someone", "iat": now, "exp": now + dt.timedelta(hours=1)},
                           get_settings().jwt_secret.get_secret_value(), algorithm="HS256")
        client.cookies.set(COOKIE_NAME, login)
        assert client.get(f"{D1}/auth/me").status_code == 401


class TestRulesInFrontOfTheService:
    def test_a_viewer_can_read_but_not_change(self, client):
        _open(client, role="viewer")
        assert client.get(f"{D1}/auth/me").status_code == 200
        assert client.post(f"{D1}/cases", json={"case_id": "CASE-001"}).status_code == 403
        assert client.delete(f"{D1}/imports/1").status_code == 403

    def test_a_viewer_may_verify_integrity_only(self, client):
        _open(client, role="viewer")
        assert client.post(f"{D1}/source-files/abc/verify-integrity").status_code not in (401, 403)
        assert client.post(f"{D1}/source-files/abc/process").status_code == 403

    def test_a_viewers_upload_is_refused_before_the_body_is_read(self, client):
        _open(client, role="viewer")
        r = client.post(f"{D1}/imports", content=b"a,b\n" * 100000, headers={"content-type": "multipart/form-data; boundary=x"})
        assert r.status_code == 403

    def test_an_upload_without_a_session_is_refused(self, client):
        r = client.post(f"{D1}/imports", content=b"x", headers={"content-type": "multipart/form-data; boundary=x"})
        assert r.status_code == 401

    def test_a_case_named_in_the_query_must_be_the_open_case(self, client):
        _open(client, case_id="CASE-001")
        assert client.get(f"{D1}/imports?case_id=CASE-002").status_code == 403
        assert client.get(f"{D1}/imports?CASE_ID=CASE-002").status_code == 403

    def test_a_case_in_a_json_body_must_be_the_open_case_at_any_depth(self, client):
        _open(client, case_id="CASE-001")
        assert client.post(f"{D1}/cases", json={"case_id": "CASE-002"}).status_code == 403
        assert client.post(f"{D1}/cases", json={"items": [{"case_id": "CASE-002"}]}).status_code == 403
        assert client.post(f"{D1}/cases", json={"case_id": "CASE-001"}).status_code not in (401, 403)

    def test_an_oversized_json_body_is_refused(self, client):
        _open(client)
        r = client.post(f"{D1}/cases", content=b"{" + b" " * (3 * 1024 * 1024) + b"}", headers={"content-type": "application/json"})
        assert r.status_code == 413

    @pytest.mark.parametrize("bad", ["%2e%2e/secret", "a/%2e%2e/b", "a%5Cb", "a%00b"])
    def test_path_tricks_are_refused(self, client, bad):
        _open(client)
        assert client.get(f"{D1}/{bad}").status_code == 400


class TestSettingsFromTheApplication:
    """The service's settings are built from the main application's: the values the CDR launcher gave the old process."""

    def test_values(self):
        from app.cdr.core.config import get_settings as d1_settings

        app_settings, d1 = get_settings(), d1_settings()
        assert d1.db_user == "cdr_it_migrator" and d1.db_name == app_settings.postgres_db
        assert d1.auth_mode == "session"
        assert d1.evidence_storage_dir == app_settings.cdr_root_data / "d1-evidence"
        assert d1.upload_temp_dir == app_settings.cdr_root_data / "d1-spool"
        assert d1.asn1_profile_dir.is_dir() and d1.asn1_profile_dir.name == "asn1_profiles"
        assert d1.cdr_active_msisdn_rule == ("in-msisdn.v1" if app_settings.cdr_profile == "india" else "np-msisdn.v1")

    def test_the_login_password_is_the_one_the_provisioning_sets(self):
        """Provisioning (app/cdr/provisioning/common.py role_password) and the application derive the same password."""
        import hashlib
        import hmac

        from app.cdr.core.config import get_settings as d1_settings
        from app.cdr_host.keys import master_secret

        expected = hmac.new(master_secret(get_settings()).encode(), b"pw:cdr_it_migrator", hashlib.sha256).hexdigest()
        assert d1_settings().db_password.get_secret_value() == expected

    def test_environment_variables_of_the_main_process_do_not_change_them(self, monkeypatch):
        from app.cdr.core import config

        monkeypatch.setenv("DB_HOST", "evil.example")
        monkeypatch.setenv("CDR_D1_DB_HOST", "evil.example")
        config.get_settings.cache_clear()
        try:
            assert config.get_settings().db_host != "evil.example"
        finally:
            config.get_settings.cache_clear()
