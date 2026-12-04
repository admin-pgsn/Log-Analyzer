"""CDR search & analytics (D2) inside the main application: who it thinks the caller is, and what is refused before it runs.

D2 used to be a separate process behind a forwarding proxy that put the analyst's name in an `X-Analyst-Id` header. It is mounted in
this application now (app/cdr/main.py at /api/cdr/proxy/d2); the checks that were in the proxy run in front of it
(app/cdr/api/session_guard.py) and the analyst comes from the session. No database is used: the connection is replaced.
"""

import hashlib
import hmac
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from app.cdr_host.keys import master_secret
from app.cdr_host.session import COOKIE_NAME, make_session
from app.core.config import get_settings

D2 = "/api/cdr/proxy/d2"
ROOT = "/api/cdr/proxy/d2-root"


def _open(client, case_id="CASE-001", username="analyst1", role="investigator"):
    client.cookies.set(COOKIE_NAME, make_session(get_settings(), username=username, role=role, case_id=case_id)[0])
    return client


CASES = [{"case_id": cid, "created_at": None, "record_count": n, "first_record_at": None, "last_record_at": None}
         for cid, n in (("CASE-001", 8), ("CASE-002", 5), ("CASE-003", 1))]


@pytest.fixture
def audit_log():
    return []


@pytest.fixture
def client(monkeypatch, audit_log):
    from app.cdr.api.routes import search
    from app.cdr.db.connections import get_db
    from app.cdr.main import analytics_config
    from app.main import app

    mounted = next(route.app for route in app.routes if getattr(route, "path", None) == D2)
    mounted.dependency_overrides[get_db] = lambda: object()  # no database
    monkeypatch.setattr(search.repo, "list_cases", lambda conn: list(CASES))
    monkeypatch.setattr(search.audit_service, "record", lambda conn, analyst, **kw: audit_log.append((analyst, kw)))
    analytics_config.get_settings.cache_clear()
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    mounted.dependency_overrides.clear()
    analytics_config.get_settings.cache_clear()


class TestCaller:
    def test_the_analyst_is_the_session_user_whatever_the_browser_says(self, client, audit_log):
        _open(client, username="meera")
        r = client.get(f"{D2}/cases", headers={"X-Analyst-Id": "forged", "Authorization": "Bearer attacker"})
        assert r.status_code == 200
        analyst, _ = audit_log[-1]
        assert analyst.analyst_id == "meera" and analyst.auth_mode == "session"
        assert r.headers["x-auth-mode"] == "session"

    def test_no_session_is_401(self, client):
        assert client.get(f"{D2}/cases").status_code == 401
        assert client.get(f"{D2}/search?case_id=CASE-001").status_code == 401

    def test_only_the_open_case_is_listed(self, client, audit_log):
        _open(client, case_id="CASE-002")
        body = client.get(f"{D2}/cases").json()
        assert [c["case_id"] for c in body["items"]] == ["CASE-002"] and body["items"][0]["record_count"] == 5
        assert audit_log[-1][1]["result_count"] == 1  # what was returned, not what exists

    def test_a_case_without_records_is_still_listed_with_none(self, client):
        _open(client, case_id="CASE-NEW")
        items = client.get(f"{D2}/cases").json()["items"]
        assert items == [{"case_id": "CASE-NEW", "created_at": None, "record_count": 0, "first_record_at": None, "last_record_at": None}]


class TestRulesInFrontOfTheService:
    def test_a_viewer_can_read_but_not_change(self, client):
        _open(client, role="viewer")
        assert client.get(f"{D2}/cases").status_code == 200
        assert client.put(f"{D2}/labels?case_id=CASE-001", json={"number": "1", "label": "suspect"}).status_code == 403
        assert client.delete(f"{D2}/labels?case_id=CASE-001").status_code == 403

    def test_a_case_in_the_query_must_be_the_open_case(self, client):
        _open(client, case_id="CASE-001")
        assert client.get(f"{D2}/search?case_id=CASE-002").status_code == 403
        assert client.get(f"{D2}/analytics/summary?CASE_ID=CASE-002").status_code == 403

    def test_a_case_in_a_json_body_must_be_the_open_case_at_any_depth(self, client):
        _open(client, case_id="CASE-001")
        bad = client.put(f"{D2}/labels?case_id=CASE-001", json={"items": [{"case_id": "CASE-002", "number": "1"}]})
        assert bad.status_code == 403
        ok = client.put(f"{D2}/labels?case_id=CASE-001", json={"case_id": "CASE-001", "number": "1", "label": "suspect"})
        assert ok.status_code not in (401, 403)

    def test_the_services_own_import_is_not_reachable(self, client):
        _open(client)
        for method in ("get", "post"):
            r = getattr(client, method)(f"{D2}/import")
            assert r.status_code == 403 and "Import & Evidence" in r.json()["detail"]

    @pytest.mark.parametrize("bad", ["%2e%2e/secret", "a/%2e%2e/b", "a%5Cb", "a%00b"])
    def test_path_tricks_are_refused(self, client, bad):
        _open(client)
        assert client.get(f"{D2}/{bad}").status_code == 400


class TestHealthAndProfile:
    def test_profile_is_answered_here(self, client):
        _open(client)
        r = client.get(f"{ROOT}/api/profile")
        assert r.status_code == 200
        assert r.json()["cdr_source"] == "c01_view" and "supported_msisdn_rules" in r.json()

    def test_health_checks_the_database(self, client, monkeypatch):
        from contextlib import nullcontext

        from app.cdr.api.routes import analytics_info

        _open(client)
        fake = SimpleNamespace(cursor=lambda: nullcontext(SimpleNamespace(execute=lambda sql: None)))
        monkeypatch.setattr(analytics_info, "get_connection", lambda: nullcontext(fake))
        r = client.get(f"{ROOT}/health")
        assert r.status_code == 200 and r.json()["status"] == "healthy" and r.json()["auth_mode"] == "session"

    def test_a_broken_database_is_a_clear_500(self, client, monkeypatch):
        from app.cdr.api.routes import analytics_info

        _open(client)

        def refuse():
            raise OSError("database down")

        monkeypatch.setattr(analytics_info, "get_connection", refuse)
        r = client.get(f"{ROOT}/health")
        assert r.status_code == 500 and "Database connection failed" in r.json()["detail"]

    def test_nothing_else_is_reachable_this_way(self, client):
        _open(client)
        assert client.get(f"{ROOT}/docs").status_code == 403
        assert client.get(f"{ROOT}/openapi.json").status_code == 403

    def test_a_session_is_needed(self, client):
        assert client.get(f"{ROOT}/api/profile").status_code == 401


class TestMisconfiguration:
    def test_an_invalid_configuration_answers_503_not_500(self, client, monkeypatch):
        from app.cdr.main import analytics_config

        _open(client)

        def broken():
            raise analytics_config.ConfigurationError("test")

        analytics_config.get_settings.cache_clear()
        monkeypatch.setattr(analytics_config, "_build_settings", broken)
        r = client.get(f"{D2}/analytics/summary?case_id=CASE-001")
        assert r.status_code == 503 and "not configured" in r.json()["detail"]


class TestSettingsFromTheApplication:
    def test_values(self):
        from app.cdr.core.analytics_config import values_from_application

        app_settings = get_settings()
        v = values_from_application(app_settings)
        assert v["DB_USER"] == "cdr_it_d2" and v["AUDIT_DB_USER"] == "cdr_it_audit_w"
        assert v["CDR_SOURCE"] == "c01_view" and v["AUTH_MODE"] == "session"
        assert v["DB_NAME"] == app_settings.postgres_db and v["AUDIT_DB_NAME"] == app_settings.postgres_db
        assert v["DB_SCHEMA"] == v["AUDIT_DB_SCHEMA"] == "cdr"  # one schema for the whole CDR module
        expected = hmac.new(master_secret(app_settings).encode(), b"pw:cdr_it_d2", hashlib.sha256).hexdigest()
        assert v["DB_PASSWORD"] == expected

    def test_the_environment_of_the_main_process_does_not_change_them(self, monkeypatch):
        from app.cdr.core import analytics_env

        monkeypatch.setenv("DB_HOST", "evil.example")
        monkeypatch.setenv("AUDIT_DB_NAME", "evil")
        assert analytics_env.getenv("DB_HOST") != "evil.example" and analytics_env.getenv("AUDIT_DB_NAME") != "evil"

    def test_the_audit_store_needs_the_schema_of_each_named(self):
        from app.cdr.core import analytics_config, analytics_env
        from app.cdr.db import audit_store

        values = analytics_config.values_from_application(get_settings())
        try:
            analytics_env.configure(values)
            audit_store.validate_configuration()  # the deployment's own values pass: same database, the one CDR schema
            analytics_env.configure({**values, "AUDIT_DB_SCHEMA": ""})
            with pytest.raises(analytics_config.ConfigurationError):
                audit_store.validate_configuration()
            analytics_env.configure({**values, "DB_SCHEMA": ""})
            with pytest.raises(analytics_config.ConfigurationError):
                audit_store.validate_configuration()
        finally:
            analytics_env.configure(values)

    def test_the_connection_names_its_tls_mode(self):
        from app.cdr.db import connections

        assert connections._connect_kwargs()["sslmode"]  # D2 relied on the PGSSLMODE variable: never set in the shared process
