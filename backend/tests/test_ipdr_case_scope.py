"""IPDR Analysis: a person sees, and can use, only the cases they are assigned to. All names are fictional."""

import asyncio

import pytest
from cm_support import create_case
from fastapi import HTTPException

from app.api import ipdr_proxy
from app.ipdr.api.deps import open_case
from app.ipdr.security.accounts import Principal
from app.ipdr.security.tokens import LocalJwtProvider, TokenError

SECRET = "x" * 40


def _principal(allowed) -> Principal:
    return Principal(1, "fictional", "Fictional", frozenset(), frozenset(), allowed_cases=allowed)


class _Conn:
    """Answers the 'is the case open' question for any case, so only the token's limit decides."""

    def execute(self, *_a, **_k):
        class _R:
            @staticmethod
            def scalar():
                return "open"

        return _R()


# ---------------------------------------------------------------- token and principal
def test_a_token_carries_its_case_limit_and_it_cannot_be_forged():
    auth = LocalJwtProvider(SECRET, 30)
    limited, _ = auth.issue(7, cases=["KH-2026-0003", "KH-2026-0003", "KH-2026-0001"])
    assert auth.validate(limited).cases == ("KH-2026-0001", "KH-2026-0003")
    nobody, _ = auth.issue(7, cases=[])
    assert auth.validate(nobody).cases == ()          # an empty list means no case at all, not every case
    unlimited, _ = auth.issue(7)
    assert auth.validate(unlimited).cases is None
    with pytest.raises(TokenError):                  # another key: refused
        LocalJwtProvider("y" * 40, 30).validate(limited)


def test_a_limited_principal_opens_only_its_own_cases():
    limited = _principal(frozenset({"KH-2026-0003"}))
    open_case(_Conn(), "KH-2026-0003", limited)      # allowed
    for other in ("KH-2026-0001", "kh-2026-0003", ""):
        with pytest.raises(HTTPException) as err:
            open_case(_Conn(), other, limited)
        assert err.value.status_code == 404
    with pytest.raises(HTTPException):
        open_case(_Conn(), "KH-2026-0003", _principal(frozenset()))   # no case at all
    open_case(_Conn(), "KH-2026-0001", _principal(None))               # not limited (IPDR's own login): unchanged
    open_case(_Conn(), "KH-2026-0001")                                 # old call style: unchanged


# ---------------------------------------------------------------- the list the proxy builds
class _IpdrStub:
    """Stands in for the IPDR sub-app: no cases yet; records what the proxy creates."""

    def __init__(self):
        self.created: list[str] = []

    async def __call__(self, scope, receive, send):
        body = b""
        while True:
            message = await receive()
            body += message.get("body", b"")
            if not message.get("more_body"):
                break
        if scope["method"] == "POST":
            import json

            self.created.append(json.loads(body)["case_ref"])
            status, payload = 201, b"{}"
        else:
            status, payload = 200, b"[]"
        await send({"type": "http.response.start", "status": status, "headers": [(b"content-type", b"application/json")]})
        await send({"type": "http.response.body", "body": payload})


def test_the_proxy_lists_only_the_cases_the_user_may_open(cm_client, db_session):
    supervisor = cm_client("sup.ipdr", "supervisor")
    lead = cm_client("inv.ipdr")
    stranger = cm_client("inv.ipdr.other")
    mine = create_case(supervisor, lead_investigator_id=str(lead.user.id), supervisor_id=str(supervisor.user.id))["display_id"]
    theirs = create_case(supervisor, lead_investigator_id=str(stranger.user.id),
                         supervisor_id=str(supervisor.user.id))["display_id"]

    stub = _IpdrStub()
    refs = asyncio.run(ipdr_proxy._sync_cases(db_session, lead.user, "token", stub))
    assert mine in refs and theirs not in refs
    assert set(stub.created) == set(refs)            # nothing about the other person's case reaches IPDR

    stub_other = _IpdrStub()
    refs_other = asyncio.run(ipdr_proxy._sync_cases(db_session, stranger.user, "token", stub_other))
    assert theirs in refs_other and mine not in refs_other


def test_a_person_with_no_case_gets_an_empty_list(cm_client, db_session):
    nobody = cm_client("inv.ipdr.none")
    assert asyncio.run(ipdr_proxy._sync_cases(db_session, nobody.user, "token", _IpdrStub())) == []

