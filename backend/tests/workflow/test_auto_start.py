"""Auto-start (MC-307): a finished sprint task starts the next one of its sprint."""

import asyncio
import uuid

import pytest
from fastapi import HTTPException
from sqlalchemy import update

from app.auth.models import User
from app.core.db import SessionLocal
from app.projects.models import BoardColumn, Project
from app.tasks.models import Task
from app.workflow import auto_start, engine, finish
from app.workflow.models import (
    AutoStartRequest,
    AutoStartState,
    Needs,
    Stage,
    TaskWorkflow,
    WorkflowStatus,
)
from tests.agent_runs.test_dispatch import _task
from tests.workflow.test_build import _last, _review
from tests.workflow.test_engine import _board, _events, _finish, _runs, _until, _wf
from tests.workflow.test_review_done import _final_review, _patch_project, _report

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


# ---- the rule ----

async def _set(model, where, **values):
    async with SessionLocal() as s:
        await s.execute(update(model).where(where).values(**values))
        await s.commit()


async def _tick_after_finish(b):
    await _finish_now(b.task_id)
    assert (await _request(b.task_id)).state == AutoStartState.pending
    await auto_start.tick()


async def _nothing(task_id) -> list[dict]:
    return [e.data for e in await _events(task_id, "auto_start.nothing")]


async def test_the_next_card_starts_as_the_starter(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    nxt = _next(tc, b, sprint_id, cols)
    nxt_id = uuid.UUID(nxt["id"])
    await _tick_after_finish(b)

    assert str(await _column_of(nxt_id)) == cols["working"]["id"]
    wf = await _wf(nxt_id)
    assert (wf.status, wf.stage) == (WorkflowStatus.running, Stage.brainstorm)
    [run] = await _runs(nxt_id)
    assert run.requested_by == b.manager.id
    [started] = await _events(nxt_id, "workflow.started")
    assert started.actor_user_id == b.manager.id
    [moved] = await _events(nxt_id, "status_changed")
    assert moved.data["by"] == "workflow" and moved.data["to_column"] == cols["working"]["id"]
    assert [e.data for e in await _events(nxt_id, "auto_start.started")] == [{"after": b.key}]
    assert [e.data for e in await _events(b.task_id, "auto_start.started_next")] == [{"key": nxt["key"]}]
    req = await _request(b.task_id)
    assert req.state == AutoStartState.done and req.handled_at is not None


async def test_board_order_is_respected(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    first = _next(tc, b, sprint_id, cols, title="First")
    second = _next(tc, b, sprint_id, cols, title="Second")
    await _set(Task, Task.id == uuid.UUID(second["id"]), position=first["position"] - 1)
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(second["id"]))) == cols["working"]["id"]
    assert str(await _column_of(uuid.UUID(first["id"]))) == cols["todo"]["id"]
    assert await _wf(uuid.UUID(first["id"])) is None


async def test_backlog_cards_are_not_taken(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    backlog = _next(tc, b, sprint_id, cols, column="backlog")
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(backlog["id"]))) == cols["backlog"]["id"]
    assert await _nothing(b.task_id) == [{"reason": "none_eligible", "sprint": SPRINT}]
    assert (await _request(b.task_id)).state == AutoStartState.done


async def test_an_agent_card_in_progress_reaches_the_limit(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    busy = _next(tc, b, sprint_id, cols, title="Busy")
    await _set(Task, Task.id == uuid.UUID(busy["id"]), column_id=uuid.UUID(cols["working"]["id"]))
    nxt = _next(tc, b, sprint_id, cols)
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(nxt["id"]))) == cols["todo"]["id"]
    assert await _nothing(b.task_id) == [{"reason": "limit", "count": 1, "limit": 1}]


async def test_a_persons_card_in_progress_does_not_count(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    r = tc.post("/api/projects/PAY/tasks", json={
        "title": "Mine", "assignee_user_id": str(b.manager.id), "column_id": cols["working"]["id"]})
    assert r.status_code == 201, r.text
    nxt = _next(tc, b, sprint_id, cols)
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(nxt["id"]))) == cols["working"]["id"]


async def test_a_limit_of_two_lets_the_next_start(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    _patch_project(tc, auto_start_limit=2)
    busy = _next(tc, b, sprint_id, cols, title="Busy")
    await _set(Task, Task.id == uuid.UUID(busy["id"]), column_id=uuid.UUID(cols["working"]["id"]))
    nxt = _next(tc, b, sprint_id, cols)
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(nxt["id"]))) == cols["working"]["id"]


@pytest.mark.parametrize("how", ["cleared", "deactivated"])
async def test_no_starter(db, tc_factory, how):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    nxt = _next(tc, b, sprint_id, cols)
    if how == "cleared":
        await _set(Project, Project.key == "PAY", auto_start_by=None)
    else:
        await _set(User, User.id == b.manager.id, status="deactivated")
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(nxt["id"]))) == cols["todo"]["id"]
    assert await _nothing(b.task_id) == [{"reason": "no_starter"}]


@pytest.mark.parametrize("change", ["option_off", "sprint_completed"])
async def test_a_change_after_the_finish_is_silent(db, tc_factory, change):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    nxt = _next(tc, b, sprint_id, cols)
    await _finish_now(b.task_id)
    if change == "option_off":
        _patch_project(tc, auto_start_next=False)
    else:
        r = tc.post(f"/api/sprints/{sprint_id}/complete", json={"move_open_to": "backlog"})
        assert r.status_code == 200, r.text
    await auto_start.tick()
    assert (await _request(b.task_id)).state == AutoStartState.done
    assert await _nothing(b.task_id) == []
    assert await _events(b.task_id, "auto_start.started_next") == []
    assert str(await _column_of(uuid.UUID(nxt["id"]))) != cols["working"]["id"]
    assert await _wf(uuid.UUID(nxt["id"])) is None


async def test_no_working_column(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    nxt = _next(tc, b, sprint_id, cols)
    await _set(BoardColumn, BoardColumn.id == uuid.UUID(cols["working"]["id"]), category="review")
    await _tick_after_finish(b)
    assert str(await _column_of(uuid.UUID(nxt["id"]))) == cols["todo"]["id"]
    assert await _nothing(b.task_id) == [{"reason": "no_column"}]


async def test_an_error_in_the_rule_fails_the_request_once(db, tc_factory, monkeypatch):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    _next(tc, b, sprint_id, cols)
    calls = []

    async def boom(*args, **kwargs):
        calls.append(1)
        raise RuntimeError("boom")

    monkeypatch.setattr(auto_start, "_run", boom)
    await _tick_after_finish(b)
    req = await _request(b.task_id)
    assert req.state == AutoStartState.failed and req.handled_at is not None
    await auto_start.tick()
    assert calls == [1]
    assert (await _request(b.task_id)).state == AutoStartState.failed


# ---- cards that cannot start are skipped ----

def _id(card: dict) -> uuid.UUID:
    return uuid.UUID(card["id"])


async def _only_second_starts(b, cols, top, second):
    """The rule skips the top card: the one below it starts, the top one stays in To Do with no workflow."""
    await _tick_after_finish(b)
    assert str(await _column_of(_id(second))) == cols["working"]["id"]
    assert str(await _column_of(_id(top))) == cols["todo"]["id"]
    assert [e.data for e in await _events(b.task_id, "auto_start.started_next")] == [{"key": second["key"]}]


@pytest.mark.parametrize("where", ["other_sprint", "no_sprint"])
async def test_other_sprints_and_the_backlog_are_skipped(db, tc_factory, where):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    if where == "other_sprint":
        other = tc.post("/api/projects/PAY/sprints",
                        json={"name": "Later", "goal": "", "start_date": "2026-12-13", "end_date": "2026-12-26"})
        assert other.status_code == 201, other.text
        top = _next(tc, b, other.json()["id"], cols, title="Top")
    else:
        top = _next(tc, b, None, cols, title="Top")
    second = _next(tc, b, sprint_id, cols, title="Second")
    await _set(Task, Task.id == _id(second), position=top["position"] + 1)
    await _only_second_starts(b, cols, top, second)
    assert await _wf(_id(top)) is None


async def test_cards_without_an_agent_are_skipped(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    r = tc.post("/api/projects/PAY/tasks", json={"title": "Top", "column_id": cols["todo"]["id"]})
    assert r.status_code == 201, r.text
    top = r.json()
    _in_sprint(tc, top["key"], sprint_id)
    second = _next(tc, b, sprint_id, cols, title="Second")
    await _set(Task, Task.id == _id(second), position=top["position"] + 1)
    await _only_second_starts(b, cols, top, second)


@pytest.mark.parametrize("kind", ["epic", "subtask"])
async def test_epics_and_subtasks_are_skipped(db, tc_factory, kind):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    if kind == "epic":
        body = {"type": "epic"}
    else:  # a subtask's parent is a story, task or bug
        body = {"type": "subtask", "parent_id": _next(tc, b, None, cols, title="Parent", column="backlog")["id"]}
    r = tc.post("/api/projects/PAY/tasks", json={"title": "Top", "column_id": cols["todo"]["id"], **body})
    assert r.status_code == 201, r.text
    top = r.json()
    # the API keeps epics out of sprints and may refuse an agent on them: set both directly
    await _set(Task, Task.id == _id(top), sprint_id=uuid.UUID(sprint_id),
               assignee_agent_id=uuid.UUID(b.agent["id"]), position=-1000)
    second = _next(tc, b, sprint_id, cols, title="Second")
    await _only_second_starts(b, cols, top, second)
    assert await _wf(_id(top)) is None


async def test_blocked_cards_are_skipped(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    top = _next(tc, b, sprint_id, cols, title="Top")
    second = _next(tc, b, sprint_id, cols, title="Second")
    blocker = _next(tc, b, None, cols, title="Blocker", column="backlog")
    r = tc.post(f"/api/tasks/{blocker['key']}/links", json={"target_key": top["key"], "kind": "blocks"})
    assert r.status_code == 201, r.text
    await _only_second_starts(b, cols, top, second)
    assert await _wf(_id(top)) is None


async def test_a_finished_blocker_does_not_block(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    top = _next(tc, b, sprint_id, cols, title="Top")
    blocker = _next(tc, b, None, cols, title="Blocker", column="backlog")
    r = tc.post(f"/api/tasks/{blocker['key']}/links", json={"target_key": top["key"], "kind": "blocks"})
    assert r.status_code == 201, r.text
    await _set(Task, Task.id == _id(blocker), column_id=uuid.UUID(cols["done"]["id"]))
    await _tick_after_finish(b)
    assert str(await _column_of(_id(top))) == cols["working"]["id"]


@pytest.mark.parametrize(("status", "needs"), [
    (WorkflowStatus.paused, None),
    (WorkflowStatus.waiting_human, Needs.escalation),
    (WorkflowStatus.running, None),
])
async def test_cards_with_a_workflow_that_is_not_idle_are_skipped(db, tc_factory, status, needs):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    top = _next(tc, b, sprint_id, cols, title="Top")
    second = _next(tc, b, sprint_id, cols, title="Second")
    async with SessionLocal() as s:
        s.add(TaskWorkflow(task_id=_id(top), status=status, needs=needs, sessions={}))
        await s.commit()
    await _only_second_starts(b, cols, top, second)
    wf = await _wf(_id(top))
    assert (wf.status, wf.needs) == (status, needs)


async def test_a_refused_card_is_noted_and_the_next_starts(db, tc_factory, monkeypatch):
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    top = _next(tc, b, sprint_id, cols, title="Top")
    second = _next(tc, b, sprint_id, cols, title="Second")
    original = engine._usable_agent

    async def refuse_top(db_, user, task):
        if task.id == _id(top):
            raise HTTPException(403, "cannot_use_agent")
        return await original(db_, user, task)

    monkeypatch.setattr(engine, "_usable_agent", refuse_top)
    await _only_second_starts(b, cols, top, second)
    assert await _wf(_id(top)) is None
    assert [e.data for e in await _events(b.task_id, "auto_start.skipped")] == [
        {"key": top["key"], "reason": "cannot_use_agent", "by": b.manager.name}]


# ---- the loop in the API process ----

async def test_the_loop_ticks_until_stopped(monkeypatch):
    monkeypatch.setattr(auto_start, "TICK_SECONDS", 0.01)
    ticks = []

    async def counting():
        ticks.append(1)
        if len(ticks) == 1:
            raise RuntimeError("boom")  # logged; the loop goes on

    monkeypatch.setattr(auto_start, "tick", counting)
    stop = asyncio.Event()
    task = asyncio.create_task(auto_start.auto_start_loop(stop))
    await _until(lambda: _true(len(ticks) >= 2), "two ticks")
    stop.set()
    await asyncio.wait_for(task, 1)


async def _true(value: bool) -> bool:
    return value


async def test_the_lifespan_starts_the_loop(db, tc_factory, monkeypatch):
    monkeypatch.setattr(auto_start, "TICK_SECONDS", 0.05)
    tc = tc_factory(lifespan=True)
    b, sprint_id, cols = await _setup_sprint(db, tc)
    nxt = _next(tc, b, sprint_id, cols)
    await _finish_now(b.task_id)

    async def started():
        return str(await _column_of(_id(nxt))) == cols["working"]["id"]

    await _until(started, "the next card in the working column")


async def test_end_to_end_local_merge(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, review = await _final_review(db, tc)
    sprint_id = _sprint(tc)
    _in_sprint(tc, b.key, sprint_id)
    _patch_project(tc, finishing_option="merge_local", auto_start_next=True)
    cols = _columns(tc)
    nxt = _next(tc, b, sprint_id, cols)

    await _review(review, "approved")
    await _finish(b.manager.id, review, "completed")
    run = await _last(b.task_id)
    assert run.workflow_role == "finish"
    await _report(run, "merged_local", pr_url=None)
    await _finish(b.manager.id, run, "completed")
    assert (await _wf(b.task_id)).status == WorkflowStatus.finished
    assert (await _request(b.task_id)).state == AutoStartState.pending

    await auto_start.tick()
    assert str(await _column_of(_id(nxt))) == cols["working"]["id"]
    assert (await _wf(_id(nxt))).status == WorkflowStatus.running
