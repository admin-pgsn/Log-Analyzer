"""CDR proxy: what actually reaches the three CDR services, and the /cdr-ui screens.

The services are replaced by a recording stub (httpx.MockTransport); nothing listens on a port and the database is not used.
"""

import datetime as dt
import json
import uuid
from pathlib import Path
from unittest.mock import MagicMock

import httpx
import jwt
import pytest
from fastapi.testclient import TestClient

from app.cdr_host.keys import D1_JWT_AUDIENCE, D1_JWT_ISSUER, LABEL_D1_JWT, LABEL_INTERNAL, derive
from app.cdr_host.session import COOKIE_NAME, make_session, read_session
from app.core.config import get_settings


def _session_cookie(case_id="CASE-001", username="analyst1", role="investigator") -> str:
    return make_session(get_settings(), username=username, role=role, case_id=case_id)[0]


class Upstream:
    """Records every request the proxy sends to a CDR service and answers like one."""

    def __init__(self):
        self.requests: list[httpx.Request] = []
        self.down = False

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if self.down:
            raise httpx.ConnectError("refused", request=request)
        self.requests.append(request)
        if request.url.path == "/__it/token":
            body = json.loads(request.content)
            return httpx.Response(200, json={"token": f"d3-token-for-{body['user']}-{body['case']}-{body['role']}"})
        if request.url.path == "/api/cdr/cases":  # D2's own list: every case that has records
            return httpx.Response(200, json={"items": [
                {"case_id": cid, "created_at": None, "record_count": n, "first_record_at": None, "last_record_at": None}
                for cid, n in (("CASE-001", 8), ("CASE-002", 5), ("CASE-003", 1))]})
        return httpx.Response(200, json={"ok": True}, headers={"set-cookie": "leak=1", "x-service": "stub"})


@pytest.fixture
def upstream():
    return Upstream()


@pytest.fixture
def client(upstream):
    from app.db.session import get_db
    from app.main import app

    app.dependency_overrides[get_db] = lambda: MagicMock()
    app.state.cdr_http = httpx.AsyncClient(transport=httpx.MockTransport(upstream))
    with TestClient(app, raise_server_exceptions=False) as c:
        yield c
    app.dependency_overrides.pop(get_db, None)
    app.state.cdr_http = None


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


class TestD1Forwarding:
    def test_credentials_are_replaced_and_url_is_mapped(self, client, upstream):
        _open(client, case_id="CASE-001", username="analyst1")
        r = client.get("/api/cdr/proxy/d1/imports?limit=5", headers={"Authorization": "Bearer attacker", "X-Analyst-Id": "evil"})
        assert r.status_code == 200
        sent = upstream.requests[-1]
        assert str(sent.url) == "http://127.0.0.1:18101/imports?limit=5"
        claims = jwt.decode(sent.headers["authorization"].removeprefix("Bearer "), derive(get_settings(), LABEL_D1_JWT),
                            algorithms=["HS256"], audience=D1_JWT_AUDIENCE, issuer=D1_JWT_ISSUER)
        assert claims["case_ids"] == ["CASE-001"] and claims["sub"] == "analyst1"
        assert "x-analyst-id" not in sent.headers and "cookie" not in sent.headers
        # nothing a service sets (cookies) reaches the browser
        assert "leak" not in r.headers.get("set-cookie", "") and r.headers["x-service"] == "stub"

    def test_query_case_must_be_the_open_case(self, client, upstream):
        _open(client, case_id="CASE-001")
        assert client.get("/api/cdr/proxy/d1/imports?case_id=CASE-002").status_code == 403
        assert client.get("/api/cdr/proxy/d1/imports?CASE_ID=CASE-002").status_code == 403
        assert not upstream.requests

    def test_viewer_cannot_write_but_can_read(self, client, upstream):
        _open(client, role="viewer")
        assert client.post("/api/cdr/proxy/d1/imports", content=b"x").status_code == 403
        assert client.delete("/api/cdr/proxy/d1/imports/1").status_code == 403
        assert client.get("/api/cdr/proxy/d1/imports").status_code == 200

    def test_upload_body_is_streamed_through(self, client, upstream):
        _open(client)
        payload = b"a,b\n" * 50000
        r = client.post("/api/cdr/proxy/d1/uploads", content=payload, headers={"content-type": "application/octet-stream"})
        assert r.status_code == 200
        assert upstream.requests[-1].content == payload

    @pytest.mark.parametrize("bad", ["%2e%2e/secret", "a/%2e%2e/b", "a%5Cb", "a%00b"])
    def test_path_tricks_are_refused(self, client, upstream, bad):
        _open(client)
        assert client.get(f"/api/cdr/proxy/d1/{bad}").status_code == 400
        assert not upstream.requests

    def test_service_down_is_a_clear_503(self, client, upstream):
        _open(client)
        upstream.down = True
        r = client.get("/api/cdr/proxy/d1/imports")
        assert r.status_code == 503 and "not running" in r.json()["detail"]


class TestD2Forwarding:
    def test_url_mapping_and_analyst_from_session(self, client, upstream):
        _open(client, case_id="CASE-001", username="meera")
        r = client.get("/api/cdr/proxy/d2/search?case_id=CASE-001&a_party=1", headers={"X-Analyst-Id": "forged"})
        assert r.status_code == 200
        sent = upstream.requests[-1]
        assert str(sent.url) == "http://127.0.0.1:18102/api/cdr/search?case_id=CASE-001&a_party=1"
        assert sent.headers["x-analyst-id"] == "meera" and "authorization" not in sent.headers

    def test_json_body_case_is_checked_at_any_depth(self, client, upstream):
        _open(client, case_id="CASE-001")
        bad = client.post("/api/cdr/proxy/d2/labels?case_id=CASE-001", json={"items": [{"case_id": "CASE-002", "number": "1"}]})
        assert bad.status_code == 403
        ok = client.post("/api/cdr/proxy/d2/labels?case_id=CASE-001", json={"case_id": "CASE-001", "number": "1"})
        assert ok.status_code == 200
        assert json.loads(upstream.requests[-1].content)["number"] == "1"

    def test_d2_own_import_is_not_reachable(self, client, upstream):
        _open(client)
        assert client.post("/api/cdr/proxy/d2/import", content=b"x").status_code == 403
        assert not upstream.requests

    def test_root_only_health_and_profile(self, client, upstream):
        _open(client)
        assert client.get("/api/cdr/proxy/d2-root/health").status_code == 200
        assert str(upstream.requests[-1].url) == "http://127.0.0.1:18102/health"
        assert client.get("/api/cdr/proxy/d2-root/api/profile").status_code == 200
        assert client.get("/api/cdr/proxy/d2-root/docs").status_code == 403
        assert client.get("/api/cdr/proxy/d2-root/openapi.json").status_code == 403


class TestD3Forwarding:
    def test_token_is_requested_per_user_case_and_role_and_cached(self, client, upstream):
        _open(client, case_id="CASE-001", username="meera", role="supervisor")
        assert client.get("/api/cdr/cases/CASE-001/locations/map").status_code == 200
        assert client.get("/api/cdr/cases/CASE-001/timeline").status_code == 200
        token_calls = [r for r in upstream.requests if r.url.path == "/__it/token"]
        assert len(token_calls) == 1  # cached for the second call
        assert token_calls[0].url.port == 18104
        assert token_calls[0].headers["x-it-internal"] == derive(get_settings(), LABEL_INTERNAL)
        assert json.loads(token_calls[0].content) == {"user": "meera", "case": "CASE-001", "role": "releaser"}
        data_call = [r for r in upstream.requests if r.url.path != "/__it/token"][0]
        assert str(data_call.url) == "http://127.0.0.1:18103/api/cdr/cases/CASE-001/locations/map"
        assert data_call.headers["authorization"] == "Bearer d3-token-for-meera-CASE-001-releaser"

    def test_roles_map_to_d3_tags(self, client, upstream):
        for role, tag in (("viewer", "viewer"), ("analyst", "analyst"), ("investigator", "importer"), ("administrator", "releaser")):
            upstream.requests.clear()
            _open(client, case_id=f"CASE-{role}", username=f"u-{role}", role=role)
            client.get(f"/api/cdr/cases/CASE-{role}/x")
            body = json.loads([r for r in upstream.requests if r.url.path == "/__it/token"][0].content)
            assert body["role"] == tag

    def test_other_case_in_url_is_refused(self, client, upstream):
        _open(client, case_id="CASE-001")
        assert client.get("/api/cdr/cases/CASE-002/timeline").status_code == 403
        assert client.get("/api/cdr/cases/CASE-002/timeline?case_id=CASE-001").status_code == 403
        assert not upstream.requests

    def test_global_d3_routes_and_unknown_roots(self, client, upstream):
        _open(client)
        assert client.get("/api/cdr/towers").status_code == 200
        assert client.get("/api/cdr/evidence/abc/verify").status_code == 200
        assert client.get("/api/cdr/d3/health").status_code == 200
        urls = [str(r.url) for r in upstream.requests if r.url.path != "/__it/token"]
        assert urls == ["http://127.0.0.1:18103/api/cdr/towers", "http://127.0.0.1:18103/api/cdr/evidence/abc/verify",
                        "http://127.0.0.1:18103/api/cdr/d3/health"]
        assert client.get("/api/cdr/secret-thing").status_code == 404

    def test_token_service_down_is_503(self, client, upstream):
        _open(client)
        upstream.down = True
        assert client.get("/api/cdr/cases/CASE-001/timeline").status_code == 503


class TestCdrUi:
    @pytest.fixture
    def dist(self, tmp_path: Path, monkeypatch):
        for app in ("d1", "d2", "d3"):
            (tmp_path / app / "assets").mkdir(parents=True)
            (tmp_path / app / "index.html").write_text(f"<html>{app}</html>")
            (tmp_path / app / "assets" / f"{app}-abc.js").write_text(f"// {app}")
        monkeypatch.setattr(get_settings(), "cdr_ui_dist", tmp_path)
        return tmp_path

    def test_pages_go_to_their_owner_and_assets_are_found_in_any(self, client, dist):
        assert client.get("/cdr-ui/").text == "<html>d2</html>"
        assert client.get("/cdr-ui/search").text == "<html>d2</html>"
        assert client.get("/cdr-ui/upload").text == "<html>d1</html>"
        assert client.get("/cdr-ui/imports/123/progress").text == "<html>d1</html>"
        assert client.get("/cdr-ui/cases/IN-1/map").text == "<html>d3</html>"
        assert client.get("/cdr-ui/towers").text == "<html>d3</html>"
        assert client.get("/cdr-ui/assets/d3-abc.js").text == "// d3"
        assert client.get("/cdr-ui/assets/d1-abc.js").text == "// d1"
        assert client.get("/cdr-ui/assets/missing.js").status_code == 404
        assert client.get("/cdr-ui/nothing.png").status_code == 404

    def test_headers_allow_framing_by_this_site_only(self, client, dist):
        r = client.get("/cdr-ui/")
        csp = r.headers["content-security-policy"]
        assert "frame-ancestors 'self'" in csp and "script-src 'self'" in csp and "x-frame-options" not in r.headers
        assert client.get("/cdr-ui/assets/d1-abc.js").headers["cache-control"].startswith("public")
        assert client.get("/cdr-ui").history or client.get("/cdr-ui", follow_redirects=False).status_code == 301

    def test_cannot_read_outside_the_screens(self, client, dist):
        (dist / "secret.txt").write_text("secret")
        for attempt in ("../secret.txt", "..%2fsecret.txt", "assets/../../secret.txt", "%2e%2e/secret.txt"):
            r = client.get(f"/cdr-ui/{attempt}")
            assert "secret" not in r.text or r.text.startswith("<html>"), attempt

    def test_not_installed_is_503(self, client, tmp_path, monkeypatch):
        monkeypatch.setattr(get_settings(), "cdr_ui_dist", tmp_path / "nothing")
        assert client.get("/cdr-ui/").status_code == 503


class TestSmallRules:
    def test_viewer_may_verify_integrity_only(self, client, upstream):
        _open(client, role="viewer")
        assert client.post("/api/cdr/proxy/d1/source-files/abc/verify-integrity").status_code == 200
        assert client.post("/api/cdr/proxy/d1/source-files/abc/other").status_code == 403


class TestD2CaseList:
    """The case list inside the search & analytics screens names the open case only (like IPDR's case list)."""

    def test_only_the_open_case_is_listed(self, client, upstream):
        _open(client, case_id="CASE-002")
        body = client.get("/api/cdr/proxy/d2/cases").json()
        assert [c["case_id"] for c in body["items"]] == ["CASE-002"] and body["items"][0]["record_count"] == 5
        sent = upstream.requests[-1]
        assert sent.headers["x-analyst-id"] == "analyst1" and "authorization" not in sent.headers

    def test_a_case_without_records_is_still_listed_with_none(self, client):
        _open(client, case_id="CASE-NEW")
        body = client.get("/api/cdr/proxy/d2/cases").json()
        assert body["items"] == [{"case_id": "CASE-NEW", "created_at": None, "record_count": 0,
                                  "first_record_at": None, "last_record_at": None}]

    def test_needs_a_session_and_reports_a_service_that_is_down(self, client, upstream):
        assert client.get("/api/cdr/proxy/d2/cases").status_code == 401
        _open(client)
        upstream.down = True
        assert client.get("/api/cdr/proxy/d2/cases").status_code == 503
