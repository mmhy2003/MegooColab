"""An agent's "answers questions first": off by default, changed only by its owner, shown with the agent (MC-335)."""

from tests.factories import login, make_project, make_user


async def _agent(client, **body):
    body.setdefault("program", "claude_code")
    r = await client.post("/api/agents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _mine(client, agent_id):
    return next(a for a in (await client.get("/api/agents/mine")).json() if a["id"] == agent_id)


async def test_a_new_agent_does_not_answer_first(client, db):
    await login(client, await make_user(db))
    a = await _agent(client)
    assert a["answers_first"] is False
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_the_owner_ticks_and_unticks_it(client, db):
    await login(client, await make_user(db))
    a = await _agent(client)
    r = await client.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    assert r.status_code == 200 and r.json()["answers_first"] is True
    assert (await _mine(client, a["id"]))["answers_first"] is True
    # a PATCH without it leaves it as it is
    r = await client.patch(f"/api/agents/{a['id']}", json={"max_concurrent_runs": 2})
    assert r.json()["answers_first"] is True
    r = await client.patch(f"/api/agents/{a['id']}", json={"answers_first": False})
    assert r.json()["answers_first"] is False
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_only_the_owner_changes_it(client, client_factory, db):
    owner, other = await make_user(db), await make_user(db)
    await login(client, owner)
    a = await _agent(client)
    c = client_factory()
    await login(c, other)
    r = await c.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    assert r.status_code == 404 and r.json()["detail"] == "agent_not_found"
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_a_projects_agents_carry_it(client, client_factory, db):
    owner, member = await make_user(db), await make_user(db)
    await make_project(client, db, "PAY", owner, member)
    await login(client, owner)
    a = await _agent(client)
    await client.put(f"/api/agents/{a['id']}/bindings", json={"bindings": [{"project_ref": "PAY", "local_path": "/r"}]})
    await client.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    c = client_factory()
    await login(c, member)
    [seen] = (await c.get("/api/projects/PAY/agents")).json()
    assert seen["answers_first"] is True
