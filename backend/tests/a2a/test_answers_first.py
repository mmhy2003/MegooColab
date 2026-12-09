"""A ticked agent ("Answers questions first") gets a question before an unticked one, while it is a candidate;
the asker's preference still comes first (MC-335)."""

import uuid

from sqlalchemy import select

from app.a2a.models import Question
from app.agents.models import AgentBinding
from tests.a2a.test_preference import _ask, _codex, _no_suggestions
from tests.a2a.test_routing import _agent, _cleanup, _online, _question, _route, _runs, _world
from tests.factories import login


async def _tick(client, user, agent):
    await login(client, user)
    r = await client.patch(f"/api/agents/{agent['id']}", json={"answers_first": True})
    assert r.status_code == 200, r.text


async def _routed_to(db, qid) -> str:
    [run] = await _runs(db, qid)
    return str(run.agent_id)


async def test_a_ticked_agent_answers_even_when_busier(client, db):
    m1, m2, asker = await _world(client, db)
    ticked = await _agent(client, m1, max_runs=3)
    idle = await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, idle)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        # it now runs one, the other none: it still answers first
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
    finally:
        _cleanup(m1, m2)


async def test_with_both_ticked_the_less_busy_answers(client, db):
    m1, m2, asker = await _world(client, db)
    a, b = await _agent(client, m1, max_runs=3), await _agent(client, m2, max_runs=3)
    await _tick(client, m1, a)
    await _tick(client, m2, b)
    await _online(m1, a)
    await _online(m2, b)
    try:
        first = await _routed_to(db, await _question(db, asker))
        second = await _routed_to(db, await _question(db, asker))
        assert {first, second} == {a["id"], b["id"]}
    finally:
        _cleanup(m1, m2)


async def test_an_offline_ticked_agent_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m2, other)
    try:
        assert await _routed_to(db, await _question(db, asker)) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_at_its_limit_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1, max_runs=1), await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, other)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        assert await _routed_to(db, await _question(db, asker)) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_already_tried_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, other)
    try:
        project_id = (await db.execute(select(AgentBinding.project_id))).scalars().first()
        q = Question(target_project_id=project_id, number=101, asked_by_user_id=asker.id, title="t", body="b",
                     tried_agent_ids=[ticked["id"]])
        db.add(q)
        await db.commit()
        run = await _route(q.id)
        assert str(run.agent_id) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_not_bound_to_the_project_is_not_asked(client, db):
    m1, m2, asker = await _world(client, db)
    unbound = await _agent(client, m1, bind=False)
    bound = await _agent(client, m2)
    await _tick(client, m1, unbound)
    await _online(m1, unbound)
    await _online(m2, bound)
    try:
        assert await _routed_to(db, await _question(db, asker)) == bound["id"]
    finally:
        _cleanup(m1, m2)


async def test_the_askers_chosen_agent_wins_over_the_tick(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    ticked, chosen = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, chosen)
    try:
        q = await _ask(client, asker, prefer_agent_id=chosen["id"], if_busy="another")
        assert await _routed_to(db, uuid.UUID(q["id"])) == chosen["id"]
    finally:
        _cleanup(m1, m2)


async def test_the_askers_program_wins_over_the_tick(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    codex = await _codex(client, m1)
    claude = await _agent(client, m2)
    await _tick(client, m1, codex)
    await _online(m1, codex)
    await _online(m2, claude)
    try:
        q = await _ask(client, asker, prefer_program="claude_code", if_busy="another")
        assert await _routed_to(db, uuid.UUID(q["id"])) == claude["id"]
    finally:
        _cleanup(m1, m2)


async def test_with_both_matching_the_program_the_ticked_one_answers(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    ticked = await _agent(client, m1, max_runs=3)
    idle = await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, idle)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        q = await _ask(client, asker, prefer_program="claude_code")
        assert await _routed_to(db, uuid.UUID(q["id"])) == ticked["id"]
    finally:
        _cleanup(m1, m2)
