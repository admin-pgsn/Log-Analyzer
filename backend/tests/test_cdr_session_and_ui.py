"""The CDR session cookie and the /cdr-ui screens.

The three CDR parts run inside this application: tests/test_cdr_import_inprocess.py, test_cdr_analytics_inprocess.py and
test_cdr_location_inprocess.py (the forwarding proxy these tests used to cover no longer exists).
"""

import datetime as dt
import json
import uuid
from pathlib import Path

import jwt
import pytest
from fastapi.testclient import TestClient

from app.cdr_host.session import COOKIE_NAME, make_session, read_session
from app.core.config import get_settings


def _session_cookie(case_id="CASE-001", username="analyst1", role="investigator") -> str:
    return make_session(get_settings(), username=username, role=role, case_id=case_id)[0]


@pytest.fixture
def client():
    from app.main import app

    with TestClient(app, raise_server_exceptions=False) as c:
        yield c


def _open(client, **kw):
    client.cookies.set(COOKIE_NAME, _session_cookie(**kw))
    return client


class TestSessionCookie:
    def test_roundtrip_and_a_login_token_is_not_a_cdr_session(self):
        settings = get_settings()
        cookie, lifetime = make_session(settings, username="u", role="viewer", case_id="C-1")
        assert read_session(settings, cookie)["case_id"] == "C-1"
        assert lifetime == settings.cdr_session_hours * 3600
        # a normal login token (different purpose, user id as subject) must not open CDR
        now = dt.datetime.now(dt.UTC)
        login = jwt.encode({"sub": str(uuid.uuid4()), "iat": now, "exp": now + dt.timedelta(hours=1)},
                           settings.jwt_secret.get_secret_value(), algorithm="HS256")
        assert read_session(settings, login) is None
        assert read_session(settings, None) is None

    def test_wrong_key_or_algorithm_is_refused(self):
        settings = get_settings()
        now = dt.datetime.now(dt.UTC)
        claims = {"purpose": "cdr_session", "sub": "u", "case_id": "C-1", "iat": now, "exp": now + dt.timedelta(hours=1)}
        assert read_session(settings, jwt.encode(claims, "x" * 40, algorithm="HS256")) is None
        assert read_session(settings, jwt.encode(claims, settings.jwt_secret.get_secret_value(), algorithm="HS512")) is None

    def test_shell_session_and_logout(self, client):
        assert client.get("/api/cdr/shell/session").status_code == 401
        _open(client, case_id="CASE-009", username="meera")
        body = client.get("/api/cdr/shell/session").json()
        assert body["user"] == "meera" and body["case"] == "CASE-009" and body["cases"] == ["CASE-009"]
        assert "token" not in json.dumps(body).lower()
        out = client.post("/api/cdr/shell/logout")
        assert out.status_code == 200 and COOKIE_NAME in out.headers["set-cookie"]


class TestCdrUi:
    @pytest.fixture
    def dist(self, tmp_path: Path, monkeypatch):
        (tmp_path / "assets").mkdir()
        (tmp_path / "index.html").write_text("<html>cdr</html>")
        (tmp_path / "assets" / "index-abc.js").write_text("// app")
        (tmp_path / "cdr-workspace-shell.js").write_text("// shell")
        monkeypatch.setattr(get_settings(), "cdr_ui_dist", tmp_path)
        return tmp_path

    def test_every_page_address_gets_the_one_application_and_files_are_served_as_they_are(self, client, dist):
        for page in ("", "search", "upload", "imports/123/progress", "cases/IN-1/map", "towers", "graph/anything/deeper"):
            r = client.get(f"/cdr-ui/{page}")
            assert r.status_code == 200 and r.text == "<html>cdr</html>", page
        assert client.get("/cdr-ui/assets/index-abc.js").text == "// app"
        assert client.get("/cdr-ui/cdr-workspace-shell.js").text == "// shell"
        assert client.get("/cdr-ui/assets/missing.js").status_code == 404
        assert client.get("/cdr-ui/nothing.png").status_code == 404

    def test_headers_allow_framing_by_this_site_only(self, client, dist):
        r = client.get("/cdr-ui/")
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'self'" in csp and "script-src 'self'" in csp and "x-frame-options" not in r.headers
        assert client.get("/cdr-ui/assets/index-abc.js").headers["cache-control"].startswith("public")
        assert client.get("/cdr-ui/").headers["cache-control"] in ("no-cache", "no-store")  # the page itself is not kept: it names the hashed files
        assert client.get("/cdr-ui").history or client.get("/cdr-ui", follow_redirects=False).status_code == 301

    def test_cannot_read_outside_the_screens(self, client, dist):
        (dist.parent / "secret.txt").write_text("secret")
        for attempt in ("../secret.txt", "..%2fsecret.txt", "assets/../../secret.txt", "%2e%2e/secret.txt"):
            r = client.get(f"/cdr-ui/{attempt}")
            assert "secret" not in r.text or r.text.startswith("<html>"), attempt

    def test_hidden_files_and_folders_are_never_served(self, client, dist):
        (dist / ".vite").mkdir()
        (dist / ".vite" / "manifest.json").write_text("{}")
        (dist / ".env").write_text("secret")
        assert client.get("/cdr-ui/.vite/manifest.json").status_code == 404
        assert client.get("/cdr-ui/.env").status_code == 404
        assert client.get("/cdr-ui/assets/.hidden").status_code == 404

    def test_not_installed_is_503(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(get_settings(), "cdr_ui_dist", tmp_path / "nothing")
        assert client.get("/cdr-ui/").status_code == 503
