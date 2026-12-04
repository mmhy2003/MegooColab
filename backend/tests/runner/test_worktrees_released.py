"""Where a worktree may be released (MC-255): the owners of the agents that ran there get `worktrees.released`, so
their runners check their worktrees."""

import asyncio
import uuid

from app.agents.models import Agent
from app.auth.models import Role
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.events import Event, EventHub
from app.projects.models import ColumnCategory, Project
from app.runner import worktrees
from app.runner.worktrees import WORKTREES_RELEASED, released
from app.workflow import engine
from tests.factories import login, make_project, make_user
from tests.runner.test_worktrees_judge import _question, _run
from tests.search.test_documents import _task


def spy_released(monkeypatch) -> list[Event]:
    """The `worktrees.released` events published from here on (still published for real)."""
    seen: list[Event] = []
    real = worktrees.publish

    async def spy(db, event):
        if event.type == WORKTREES_RELEASED:
            seen.append(event)
        await real(db, event)

    monkeypatch.setattr(worktrees, "publish", spy)
    return seen


async def _project(client, db) -> Project:
    project_json, _manager, _team = await make_project(client, db, "PAY")
    return await db.get(Project, uuid.UUID(project_json["id"]))


async def _agent(db, owner) -> Agent:
    agent = Agent(owner_id=owner.id, name=f"laptop-{uuid.uuid4().hex[:6]}", program="claude_code")
    db.add(agent)
    await db.commit()
    return agent


async def _ran(db, owner, *, task=None, question=None) -> Agent:
    agent = await _agent(db, owner)
    db.add(_run(agent, owner, task=task, question=question))
    await db.commit()
    return agent


async def test_one_event_per_owner_and_none_without_runs(client, db, monkeypatch):
    seen = spy_released(monkeypatch)
    project = await _project(client, db)
    task = await _task(db, project, number=1)
    idle = await _task(db, project, number=2)
    one, two = await make_user(db), await make_user(db)
    await _ran(db, one, task=task)
    await _ran(db, one, task=task)
    await released(db, task_ids=[task.id])
    assert [e.user_id for e in seen] == [one.id]
    seen.clear()
    await _ran(db, two, task=task)
    await released(db, task_ids=[task.id])
    assert sorted(e.user_id for e in seen) == sorted([one.id, two.id])
    seen.clear()
    await released(db, task_ids=[idle.id])
    await released(db)
    assert seen == []


async def test_question_runs_publish(client, db, monkeypatch):
    seen = spy_released(monkeypatch)
    project = await _project(client, db)
    q = await _question(db, project, 1)
    owner = await make_user(db)
    await _ran(db, owner, question=q)
    await released(db, question_ids=[q.id])
    assert [e.user_id for e in seen] == [owner.id]


async def test_task_delete_publishes_for_its_and_its_subtasks_runners(client, db, monkeypatch):
    project = await _project(client, db)  # the manager is logged in
    parent = await _task(db, project, number=1)
    child = await _task(db, project, number=2, parent_id=parent.id)
    project.next_task_number = 3
    await db.commit()
    one, two = await make_user(db), await make_user(db)
    await _ran(db, one, task=parent)
    await _ran(db, two, task=child)
    seen = spy_released(monkeypatch)
    r = await client.delete("/api/tasks/PAY-1")
    assert r.status_code == 204, r.text
    assert sorted(e.user_id for e in seen) == sorted([one.id, two.id])


async def test_project_delete_publishes_for_task_and_question_runners(client, db, monkeypatch):
    project = await _project(client, db)
    task = await _task(db, project, number=1)
    q = await _question(db, project, 1)
    one, two = await make_user(db), await make_user(db)
    await _ran(db, one, task=task)
    await _ran(db, two, question=q)
    await login(client, await make_user(db, role=Role.admin))
    seen = spy_released(monkeypatch)
    r = await client.delete("/api/projects/PAY")
    assert r.status_code == 204, r.text
    assert sorted(e.user_id for e in seen) == sorted([one.id, two.id])


async def test_released_is_delivered_only_when_committed(client, db):
    project = await _project(client, db)
    task = await _task(db, project, number=1)
    owner = await make_user(db)
    await _ran(db, owner, task=task)
    hub = EventHub()
    await hub.start(get_settings().database_url)
    q = hub.subscribe()
    try:
        await hub.ready.wait()
        async with SessionLocal() as s:
            await released(s, task_ids=[task.id])
            await s.rollback()
        async with SessionLocal() as s:
            await released(s, task_ids=[task.id])
            await s.commit()
        ev = await asyncio.wait_for(q.get(), timeout=2)
        assert (ev.type, ev.user_id) == (WORKTREES_RELEASED, owner.id)
    finally:
        hub.unsubscribe(q)
        await hub.stop()


async def test_workflow_finish_into_done_publishes_once(client, db, monkeypatch):
    project = await _project(client, db)
    task = await _task(db, project, number=1)
    owner = await make_user(db)
    await _ran(db, owner, task=task)
    seen = spy_released(monkeypatch)
    await engine.move_to_category(db, task, ColumnCategory.done)
    await db.commit()
    assert [e.user_id for e in seen] == [owner.id]
    await engine.move_to_category(db, task, ColumnCategory.done)  # already Done
    assert len(seen) == 1
