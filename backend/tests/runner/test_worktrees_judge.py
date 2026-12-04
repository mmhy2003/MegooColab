"""The inventory check (MC-255): which of a runner's worktrees the server still needs, released or doesn't know."""

import uuid
from datetime import UTC, datetime, timedelta

from app.a2a.models import Question
from app.agent_runs.models import AgentRun
from app.agents.models import Agent, AgentBinding
from app.core.crypto import encrypt
from app.git.models import PR_BACK_MERGE, PR_MAIN, GitConnection, TaskPullRequest
from app.projects.models import Project
from app.runner.worktrees import MAX_ITEMS, WorktreeItem, judge
from tests.factories import make_project, make_user
from tests.runner.test_runner_ws import _mint, _owner
from tests.search.test_documents import _task

T0 = datetime(2026, 11, 20, 10, 0, tzinfo=UTC)


async def _world(client, db):
    """PAY, with its counters past 9, and an owner with one agent."""
    project_json, _manager, _team = await make_project(client, db, "PAY")
    project = await db.get(Project, uuid.UUID(project_json["id"]))
    project.next_task_number = 10
    project.next_question_number = 10
    owner = await make_user(db)
    agent = Agent(owner_id=owner.id, name="laptop-claude", program="claude_code")
    db.add(agent)
    await db.commit()
    return project, owner, agent


def _run(agent, owner, *, task=None, question=None, status="completed") -> AgentRun:
    return AgentRun(task_id=task.id if task else None, question_id=question.id if question else None,
                    agent_id=agent.id, requested_by=owner.id, policy="workspace", status=status, prompt="p")


async def _ran_on(db, agent, owner, task, status="completed"):
    db.add(_run(agent, owner, task=task, status=status))
    await db.commit()


async def _connection(db) -> GitConnection:
    conn = GitConnection(name=f"GitHub-{uuid.uuid4().hex[:6]}", kind="github", base_url="https://github.com",
                         token_enc=encrypt("t"))
    db.add(conn)
    await db.commit()
    return conn


async def _pr(db, task, *, kind=PR_MAIN, state="open", connection=None, merged_at=None, head_sha=None):
    db.add(TaskPullRequest(task_id=task.id, kind=kind, url=f"https://github.com/acme/pay/pull/{kind}", state=state,
                           connection_id=connection.id if connection else None, merged_at=merged_at,
                           head_sha=head_sha))
    await db.commit()


async def _question(db, project, number, status="queued", **kw) -> Question:
    q = Question(target_project_id=project.id, number=number, title="How is it signed?", body="b", status=status, **kw)
    db.add(q)
    await db.commit()
    return q


async def _one(db, owner, agent_id, key):
    return (await judge(db, owner, [WorktreeItem(agent_id=str(agent_id), key=key)]))[0]


async def test_unknown_agents_and_bad_keys(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done")
    await _ran_on(db, agent, owner, task)
    stranger = await make_user(db)
    foreign = Agent(owner_id=stranger.id, name="theirs", program="claude_code")
    db.add(foreign)
    await db.commit()
    for agent_id, key in [(uuid.uuid4(), "PAY-1"), (foreign.id, "PAY-1"), ("not-a-uuid", "PAY-1"),
                          (agent.id, "pay-1"), (agent.id, "PAY-0"), (agent.id, "PAY-Q"), (agent.id, "PAY-1-x")]:
        answer = await _one(db, owner, agent_id, key)
        assert (answer.agent_id, answer.key, answer.state) == (str(agent_id), key, "unknown"), (agent_id, key)
        assert answer.reason is None and answer.released_at is None and answer.merged_heads is None


async def test_missing_project_is_released_deleted(client, db):
    _project, owner, agent = await _world(client, db)
    answer = await _one(db, owner, agent.id, "GONE-3")
    assert (answer.state, answer.reason, answer.released_at) == ("released", "deleted", None)


async def test_task_not_done_is_needed(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="review")
    await _ran_on(db, agent, owner, task)
    assert (await _one(db, owner, agent.id, "PAY-1")).state == "needed"


async def test_done_with_followed_open_pr_is_needed(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    await _pr(db, task, connection=await _connection(db))
    assert (await _one(db, owner, agent.id, "PAY-1")).state == "needed"


async def test_done_with_queued_run_is_needed(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    await _ran_on(db, agent, owner, task, status="queued")
    assert (await _one(db, owner, agent.id, "PAY-1")).state == "needed"


async def test_done_and_merged_is_released_pr_merged(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    merged = T0 + timedelta(hours=2)
    await _pr(db, task, state="merged", connection=await _connection(db), merged_at=merged, head_sha="abc123")
    answer = await _one(db, owner, agent.id, "PAY-1")
    assert (answer.state, answer.reason, answer.released_at, answer.merged_heads) == (
        "released", "pr_merged", merged, ["abc123"])


async def test_done_with_followed_pr_closed_is_released_pr_closed(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    await _pr(db, task, state="closed", connection=await _connection(db), head_sha="abc123")
    answer = await _one(db, owner, agent.id, "PAY-1")
    assert (answer.state, answer.reason, answer.merged_heads) == ("released", "pr_closed", None)
    assert answer.released_at is not None and answer.released_at > T0  # the closed row's updated_at


async def test_done_with_unfollowed_open_pr_is_released_done(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    await _pr(db, task)
    answer = await _one(db, owner, agent.id, "PAY-1")
    assert (answer.state, answer.reason, answer.released_at, answer.merged_heads) == ("released", "done", T0, None)


async def test_done_with_merged_unfollowed_pr_has_no_merged_heads(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    await _pr(db, task, state="merged", merged_at=T0, head_sha="abc123")
    answer = await _one(db, owner, agent.id, "PAY-1")
    assert (answer.state, answer.reason, answer.merged_heads) == ("released", "pr_merged", None)


async def test_production_fix_waits_for_its_back_merge(client, db):
    project, owner, agent = await _world(client, db)
    task = await _task(db, project, number=1, category="done", completed_at=T0)
    await _ran_on(db, agent, owner, task)
    conn = await _connection(db)
    await _pr(db, task, state="merged", connection=conn, merged_at=T0, head_sha="aaa")
    await _pr(db, task, kind=PR_BACK_MERGE, connection=conn, head_sha="bbb")
    assert (await _one(db, owner, agent.id, "PAY-1")).state == "needed"
    back = await db.get(TaskPullRequest, (task.id, PR_BACK_MERGE))
    back.state, back.merged_at = "merged", T0 + timedelta(days=1)
    await db.commit()
    answer = await _one(db, owner, agent.id, "PAY-1")
    assert (answer.state, answer.reason, answer.released_at) == ("released", "pr_merged", T0 + timedelta(days=1))
    assert sorted(answer.merged_heads) == ["aaa", "bbb"]


async def test_deleted_task(client, db):
    project, owner, agent = await _world(client, db)
    assert (await _one(db, owner, agent.id, "PAY-4")).state == "unknown"  # never bound nor ran in PAY
    db.add(AgentBinding(agent_id=agent.id, project_id=project.id, local_path="/src/pay"))
    await db.commit()
    answer = await _one(db, owner, agent.id, "PAY-4")
    assert (answer.state, answer.reason, answer.released_at) == ("released", "deleted", None)
    assert (await _one(db, owner, agent.id, "PAY-10")).state == "unknown"  # at the counter: not made yet
    assert (await _one(db, owner, agent.id, "PAY-11")).state == "unknown"


async def test_deleted_task_with_a_run_elsewhere_in_the_project(client, db):
    project, owner, agent = await _world(client, db)
    other = await _task(db, project, number=2)
    await _ran_on(db, agent, owner, other)
    answer = await _one(db, owner, agent.id, "PAY-4")
    assert (answer.state, answer.reason) == ("released", "deleted")


async def test_existing_task_the_agent_never_ran_on_is_unknown(client, db):
    project, owner, agent = await _world(client, db)
    db.add(AgentBinding(agent_id=agent.id, project_id=project.id, local_path="/src/pay"))
    await db.commit()
    await _task(db, project, number=1, category="done", completed_at=T0)
    assert (await _one(db, owner, agent.id, "PAY-1")).state == "unknown"


async def test_questions(client, db):
    project, owner, agent = await _world(client, db)
    answered = await _question(db, project, 1, "answered", answered_at=T0)
    withdrawn = await _question(db, project, 2, "withdrawn")
    open_ = await _question(db, project, 3, "draft")
    await _question(db, project, 4, "answered", answered_at=T0)  # the agent never ran on it
    db.add_all([_run(agent, owner, question=q) for q in (answered, withdrawn, open_)])
    await db.commit()
    a = await _one(db, owner, agent.id, "PAY-Q1")
    assert (a.state, a.reason, a.released_at) == ("released", "answered", T0)
    w = await _one(db, owner, agent.id, "PAY-Q2")
    assert (w.state, w.reason, w.released_at) == ("released", "withdrawn", withdrawn.updated_at)
    assert (await _one(db, owner, agent.id, "PAY-Q3")).state == "needed"
    assert (await _one(db, owner, agent.id, "PAY-Q4")).state == "unknown"
    gone = await _one(db, owner, agent.id, "PAY-Q5")  # deleted: the agent ran on a question of PAY
    assert (gone.state, gone.reason, gone.released_at) == ("released", "deleted", None)
    assert (await _one(db, owner, agent.id, "PAY-Q10")).state == "unknown"


async def test_deleted_question_without_binding_or_run_is_unknown(client, db):
    _project, owner, agent = await _world(client, db)
    assert (await _one(db, owner, agent.id, "PAY-Q5")).state == "unknown"


async def test_mixed_list_keeps_order(client, db):
    project, owner, agent = await _world(client, db)
    done = await _task(db, project, number=1, category="done", completed_at=T0)
    working = await _task(db, project, number=2, category="working")
    await _ran_on(db, agent, owner, done)
    await _ran_on(db, agent, owner, working)
    keys = ["PAY-2", "nope", "PAY-1", "GONE-1", "PAY-2"]
    answers = await judge(db, owner, [WorktreeItem(agent_id=str(agent.id), key=k) for k in keys])
    assert [(a.key, a.state) for a in answers] == [
        ("PAY-2", "needed"), ("nope", "unknown"), ("PAY-1", "released"), ("GONE-1", "released"), ("PAY-2", "needed")]


CHECK = "/api/runner/worktrees/check"


async def test_endpoint_needs_a_runner_token(db, tc_factory):
    tc = tc_factory()
    assert tc.post(CHECK, json={"worktrees": []}).status_code == 401
    await _owner(db, tc)
    mcp = _mint(tc, scopes=("mcp",), name="mcp")
    tc.cookies.clear()
    r = tc.post(CHECK, json={"worktrees": []}, headers=mcp["headers"])
    assert r.status_code == 401 and r.json()["detail"] == "unauthorized"


async def test_endpoint_refuses_too_many_entries(db, tc_factory):
    tc = tc_factory()
    _user, token = await _owner(db, tc)
    tc.cookies.clear()
    body = {"worktrees": [{"agent_id": str(uuid.uuid4()), "key": f"PAY-{i + 1}"} for i in range(MAX_ITEMS + 1)]}
    assert tc.post(CHECK, json=body, headers=token["headers"]).status_code == 422


async def test_endpoint_answers_in_request_order(client, db, tc_factory):
    project, _owner_unused, _agent_unused = await _world(client, db)
    tc = tc_factory()
    user, token = await _owner(db, tc)
    tc.cookies.clear()
    agent = Agent(owner_id=user.id, name="mine", program="claude_code")
    db.add(agent)
    await db.commit()
    done = await _task(db, project, number=1, category="done", completed_at=T0)
    working = await _task(db, project, number=2, category="working")
    await _ran_on(db, agent, user, done)
    await _ran_on(db, agent, user, working)
    body = {"worktrees": [{"agent_id": str(agent.id), "key": k} for k in ("PAY-2", "PAY-1", "x")]}
    r = tc.post(CHECK, json=body, headers=token["headers"])
    assert r.status_code == 200, r.text
    assert r.json() == {"worktrees": [
        {"agent_id": str(agent.id), "key": "PAY-2", "state": "needed"},
        {"agent_id": str(agent.id), "key": "PAY-1", "state": "released", "reason": "done",
         "released_at": "2026-11-20T10:00:00Z"},
        {"agent_id": str(agent.id), "key": "x", "state": "unknown"},
    ]}
