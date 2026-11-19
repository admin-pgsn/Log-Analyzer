"""CDR session: the real case rule (Case Management visibility), with the test database. All names are fictional."""

from cm_support import add_member, create_case, set_status

from app.cdr_host.session import CASE_COOKIE_NAME, COOKIE_NAME


def _display_id(created: dict) -> str:
    return created["display_id"]


def test_a_team_member_opens_the_session_and_a_stranger_cannot(cm_client):
    supervisor = cm_client("sup.cdr", "supervisor")
    lead = cm_client("inv.cdr")
    stranger = cm_client("inv.stranger")
    created = create_case(supervisor, lead_investigator_id=str(lead.user.id), supervisor_id=str(supervisor.user.id))
    case_id = _display_id(created)

    ok = lead.get("/api/cdr/session", params={"case_id": case_id})
    assert ok.status_code == 200, ok.text
    assert ok.json()["case_id"] == case_id
    cookies = ok.headers.get_list("set-cookie")
    assert any(c.startswith(f"{COOKIE_NAME}=") and "HttpOnly" in c for c in cookies)
    assert any(c.startswith(f"{CASE_COOKIE_NAME}=") and "HttpOnly" not in c for c in cookies)  # readable by the CDR screens
    assert "token" not in ok.text.lower()

    # a case the user is not on: same answer as a case that does not exist
    denied = stranger.get("/api/cdr/session", params={"case_id": case_id})
    missing = stranger.get("/api/cdr/session", params={"case_id": "KH-0000-9999"})
    assert denied.status_code == missing.status_code == 403
    assert denied.json() == missing.json()
    assert not denied.headers.get_list("set-cookie")


def test_a_member_added_later_gets_in_and_status_needs_login(cm_client):
    supervisor = cm_client("sup.cdr2", "supervisor")
    lead = cm_client("inv.cdr2")
    analyst = cm_client("an.cdr2", "analyst")
    created = create_case(supervisor, lead_investigator_id=str(lead.user.id), supervisor_id=str(supervisor.user.id))
    case_id = _display_id(created)
    assert analyst.get("/api/cdr/session", params={"case_id": case_id}).status_code == 403
    add_member(supervisor, created["case_id"], analyst.user, role="analyst")
    assert analyst.get("/api/cdr/session", params={"case_id": case_id}).status_code == 200
    assert analyst.get("/api/cdr/status").status_code == 200


def test_a_closed_case_is_not_opened_like_in_ipdr(cm_client):
    supervisor = cm_client("sup.cdr3", "supervisor")
    lead = cm_client("inv.cdr3")
    created = create_case(supervisor, lead_investigator_id=str(lead.user.id), supervisor_id=str(supervisor.user.id))
    case_id = _display_id(created)
    assert lead.get("/api/cdr/session", params={"case_id": case_id}).status_code == 200
    set_status(lead, created["case_id"], "under_investigation")
    set_status(lead, created["case_id"], "investigation_completed")
    set_status(supervisor, created["case_id"], "closed")
    denied = lead.get("/api/cdr/session", params={"case_id": case_id})
    assert denied.status_code == 403 and not denied.headers.get_list("set-cookie")
