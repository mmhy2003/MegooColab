"""The runner socket turns a worktrees.released user event into worktrees_check (MC-255)."""

import uuid

from app.core.db import SessionLocal
from app.core.events import Event, publish
from tests.factories import make_user
from tests.runner.test_runner_ws import (
    CURRENT_CAPABILITIES,
    URL,
    _agent,
    _hello,
    _login,
    _mint,
    _owner,
    _wait_status,
)

WORKTREES = CURRENT_CAPABILITIES + ("worktrees/1",)


async def _released(user_id: uuid.UUID) -> None:
    async with SessionLocal() as s:
        await publish(s, Event(type="worktrees.released", user_id=user_id))
        await s.commit()


def _say_hello(tc, ws, agent, capabilities) -> None:
    """Hello for one agent, processed once the agent is online."""
    ws.receive_json()
    ws.send_json(_hello([{"agent_id": agent["id"], "available": True, "problems": []}], capabilities=capabilities))
    _wait_status(tc, agent["id"], "online")


def _until_config_changed(ws) -> list[dict]:
    """The frames up to and including the next config_changed."""
    seen = []
    while not seen or seen[-1] != {"type": "config_changed"}:
        seen.append(ws.receive_json())
    return seen


async def test_runner_with_capability_gets_worktrees_check(db, tc_factory):
    tc = tc_factory(lifespan=True)
    me, token = await _owner(db, tc)
    agent = _agent(tc)
    with tc.websocket_connect(URL, headers=token["headers"]) as ws:
        _say_hello(tc, ws, agent, WORKTREES)
        tc.portal.call(_released, me.id)
        _agent(tc, name="second")  # agents.updated with a change: its config_changed follows the release on the same channel
        assert {"type": "worktrees_check"} in _until_config_changed(ws)


async def test_runner_without_capability_gets_nothing(db, tc_factory):
    tc = tc_factory(lifespan=True)
    me, token = await _owner(db, tc)
    agent = _agent(tc)
    with tc.websocket_connect(URL, headers=token["headers"]) as ws:
        _say_hello(tc, ws, agent, CURRENT_CAPABILITIES)
        tc.portal.call(_released, me.id)
        _agent(tc, name="second")  # agents.updated with a change: its config_changed follows the release on the same channel
        assert {"type": "worktrees_check"} not in _until_config_changed(ws)


async def test_other_users_runner_gets_nothing(db, tc_factory):
    tc_a, tc_b = tc_factory(lifespan=True), tc_factory()
    a, token_a = await _owner(db, tc_a)
    b = await make_user(db)
    _login(tc_b, b)
    token_b = _mint(tc_b)
    agent_a, agent_b = _agent(tc_a), _agent(tc_b)
    with (
        tc_a.websocket_connect(URL, headers=token_a["headers"]) as ws_a,
        tc_b.websocket_connect(URL, headers=token_b["headers"]) as ws_b,
    ):
        _say_hello(tc_a, ws_a, agent_a, WORKTREES)
        _say_hello(tc_b, ws_b, agent_b, WORKTREES)
        tc_a.portal.call(_released, a.id)
        _agent(tc_a, name="second")
        _agent(tc_b, name="second")
        assert {"type": "worktrees_check"} in _until_config_changed(ws_a)
        assert {"type": "worktrees_check"} not in _until_config_changed(ws_b)
