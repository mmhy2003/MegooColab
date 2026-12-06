"""Auto-start (MC-307): a finished sprint task starts the next one of its sprint."""

import uuid

import pytest

from app.core.db import SessionLocal
from app.tasks.models import Task
from app.workflow import auto_start, engine, finish
from app.workflow.models import AutoStartRequest, AutoStartState, Stage, WorkflowStatus
from tests.agent_runs.test_dispatch import _task
from tests.workflow.test_engine import _board, _events, _wf
from tests.workflow.test_review_done import _patch_project

SPRINT = "Sprint 14"


def _columns(tc) -> dict[str, dict]:
    """Backlog and To Do are both `before`; the To-do column is the last of them."""
    cols = sorted(tc.get("/api/projects/PAY/columns").json(), key=lambda c: c["position"])
    before = [c for c in cols if c["category"] == "before"]
    first = lambda cat: next(c for c in cols if c["category"] == cat)
    return {"backlog": before[0], "todo": before[-1], "working": first("working"), "done": first("done")}


def _sprint(tc, *, start=True) -> str:
    r = tc.post("/api/projects/PAY/sprints",
                json={"name": SPRINT, "goal": "", "start_date": "2026-12-01", "end_date": "2026-12-12"})
    assert r.status_code == 201, r.text
    if start:
        assert tc.post(f"/api/sprints/{r.json()['id']}/start").status_code == 200
    return r.json()["id"]


def _in_sprint(tc, key, sprint_id):
    assert tc.put(f"/api/tasks/{key}/sprint", json={"sprint_id": sprint_id}).status_code == 200


async def _setup_sprint(db, tc, *, on=True, start=True):
    """PAY-1 (the task that finishes) in a sprint; the option turned on by the manager."""
    b = await _board(db, tc)
    sprint_id = _sprint(tc, start=start)
    _in_sprint(tc, b.key, sprint_id)
    if on:
        _patch_project(tc, auto_start_next=True)
    return b, sprint_id, _columns(tc)


def _next(tc, b, sprint_id, cols, title="Next", column="todo", **body) -> dict:
    """A card assigned to the board's agent, in `column`, in the sprint (None: the backlog)."""
    t = _task(tc, b.agent, title=title, column_id=cols[column]["id"], **body)
    if sprint_id:
        _in_sprint(tc, t["key"], sprint_id)
    return t


async def _finish_now(task_id, outcome="merged_local", *, merged=False):
    """The task's workflow finishes with this outcome, as the end of the Done stage calls finish_workflow."""
    async with SessionLocal() as s:
        task = await s.get(Task, task_id)
        wf = await engine.lock_task(s, task, create=True)
        wf.stage, wf.status, wf.finish_outcome = Stage.done, WorkflowStatus.running, outcome
        await finish.finish_workflow(s, wf, task, None, merged=merged)
        await s.commit()


async def _request(task_id) -> AutoStartRequest | None:
    async with SessionLocal() as s:
        return await s.get(AutoStartRequest, task_id)


async def _column_of(task_id) -> uuid.UUID:
    async with SessionLocal() as s:
        return (await s.get(Task, task_id)).column_id


# ---- at the finish ----

async def test_option_off_records_nothing(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc, on=False)
    await _finish_now(b.task_id)
    assert await _request(b.task_id) is None
    assert await _events(b.task_id, "auto_start.nothing") == []


async def test_a_local_merge_records_a_pending_request(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, cols = await _setup_sprint(db, tc)
    await _finish_now(b.task_id, "merged_local")
    assert (await _request(b.task_id)).state == AutoStartState.pending
    assert str(await _column_of(b.task_id)) == cols["done"]["id"]


async def test_merged_by_the_caller_records_a_pending_request(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc)
    await _finish_now(b.task_id, "pr_opened", merged=True)
    assert (await _request(b.task_id)).state == AutoStartState.pending


@pytest.mark.parametrize("outcome", ["branch_kept", "branch_pushed", None])
async def test_kept_branch_leaves_a_not_merged_note(db, tc_factory, outcome):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc)
    await _finish_now(b.task_id, outcome)
    assert await _request(b.task_id) is None
    assert [e.data for e in await _events(b.task_id, "auto_start.nothing")] == [{"reason": "not_merged"}]


async def test_an_unfollowed_pull_request_is_not_merged(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc)
    await _finish_now(b.task_id, "pr_opened")
    assert await _request(b.task_id) is None
    assert [e.data for e in await _events(b.task_id, "auto_start.nothing")] == [{"reason": "not_merged"}]


async def test_sprint_not_active_is_silent(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc, start=False)
    await _finish_now(b.task_id)
    assert await _request(b.task_id) is None
    assert await _events(b.task_id, "auto_start.nothing") == []


async def test_a_task_with_no_sprint_is_silent(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b = await _board(db, tc)
    _sprint(tc)
    _patch_project(tc, auto_start_next=True)
    await _finish_now(b.task_id)
    assert await _request(b.task_id) is None
    assert await _events(b.task_id, "auto_start.nothing") == []


async def test_a_manual_drag_to_done_records_nothing(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, cols = await _setup_sprint(db, tc)
    r = tc.post(f"/api/tasks/{b.key}/move", json={"column_id": cols["done"]["id"]})
    assert r.status_code == 200, r.text
    assert str(await _column_of(b.task_id)) == cols["done"]["id"]
    assert await _request(b.task_id) is None
    assert await _events(b.task_id, "auto_start.nothing") == []


async def test_twice_makes_one_request(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _, _ = await _setup_sprint(db, tc)
    await _finish_now(b.task_id)
    async with SessionLocal() as s:
        task = await s.get(Task, b.task_id)
        wf = await engine.lock_task(s, task)
        await auto_start.request(s, wf, task, merged=True)
        await auto_start.request(s, wf, task, merged=True)
        await s.commit()
    async with SessionLocal() as s:
        rows = (await s.execute(
            AutoStartRequest.__table__.select().where(AutoStartRequest.task_id == b.task_id))).all()
    assert len(rows) == 1
    assert (await _request(b.task_id)).state == AutoStartState.pending


async def test_an_error_in_request_leaves_the_finish(db, tc_factory, monkeypatch):
    tc = tc_factory(lifespan=True)
    b, _, cols = await _setup_sprint(db, tc)

    async def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(auto_start, "_request", boom)
    await _finish_now(b.task_id)
    assert (await _wf(b.task_id)).status == WorkflowStatus.finished
    assert str(await _column_of(b.task_id)) == cols["done"]["id"]
    assert await _request(b.task_id) is None
