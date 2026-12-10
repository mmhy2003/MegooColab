"""The MCP endpoint takes a token of every level and stamps its last use on every call (MC-344)."""

import uuid
from datetime import timedelta

from sqlalchemy import update

from app.auth.models import PersonalAccessToken
from app.core.db import SessionLocal
from tests.factories import make_user
from tests.mcp.test_workflow_tools import _tool
from tests.runner.test_runner_ws import _login


def _token(tc, *scopes: str) -> dict:
    r = tc.post("/api/tokens", json={"name": "t", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def _last_used(tc, token_id: str) -> str | None:
    r = tc.get("/api/tokens")
    assert r.status_code == 200, r.text
    return next(t["last_used_at"] for t in r.json() if t["id"] == token_id)


async def _signed_in(db, tc_factory):
    user = await make_user(db)
    tc = tc_factory(lifespan=True)
    _login(tc, user)
    return user, tc


async def test_each_level_authenticates(db, tc_factory):
    user, tc = await _signed_in(db, tc_factory)
    for scopes in (["mcp_read"], ["mcp_knowledge"], ["mcp"], ["mcp_read", "runner"]):
        err, me = _tool(tc, _token(tc, *scopes)["secret"], "whoami")
        assert not err and me["id"] == str(user.id), (scopes, me)


async def test_runner_only_token_still_401(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    err, detail = _tool(tc, _token(tc, "runner")["secret"], "whoami")
    assert err and detail == "invalid_token"


async def test_last_used_is_stamped_on_every_call(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    minted = _token(tc, "mcp_read")
    assert not _tool(tc, minted["secret"], "whoami")[0]
    first = _last_used(tc, minted["token"]["id"])
    assert first is not None
    async with SessionLocal() as s:  # 30 s ago: the one-minute throttle would leave it there
        await s.execute(
            update(PersonalAccessToken)
            .where(PersonalAccessToken.id == uuid.UUID(minted["token"]["id"]))
            .values(last_used_at=PersonalAccessToken.last_used_at - timedelta(seconds=30))
        )
        await s.commit()
    earlier = _last_used(tc, minted["token"]["id"])
    assert not _tool(tc, minted["secret"], "whoami")[0]
    assert _last_used(tc, minted["token"]["id"]) > earlier
