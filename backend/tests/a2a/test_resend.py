"""Re-sending a question that went to a person (MC-322): why it went there, and who may send it back."""

import uuid

from sqlalchemy import delete, select, update

from app.a2a import service
from app.a2a.models import Question, QuestionStatus
from app.agent_runs.service import finish_run
from app.agents.models import Agent, AgentBinding
from app.audit.models import AuditLog
from app.auth.models import Role, User
from app.core.db import SessionLocal
from app.projects.models import Project
from app.tasks.models import TaskEvent
from app.teams.models import TeamMember
from tests.a2a.test_routing import _question, _world
from tests.factories import login, make_user


async def _set(qid, **values) -> None:
    async with SessionLocal() as s:
        await s.execute(update(Question).where(Question.id == qid).values(**values))
        await s.commit()


async def _get(client, user, qid) -> dict:
    await login(client, user)
    r = await client.get(f"/api/questions/{qid}")
    assert r.status_code == 200, r.text
    return r.json()


async def test_human_reason_names_each_agent_and_outcome(client, db):
    m1, m2, asker = await _world(client, db)
    alpha = Agent(owner_id=m1.id, name="alpha", program="claude_code")
    beta = Agent(owner_id=m2.id, name="beta", program="claude_code")
    db.add_all([alpha, beta])
    await db.commit()
    qid = await _question(db, asker)
    tries = [{"agent_id": str(alpha.id), "outcome": "failed"}, {"agent_id": str(beta.id), "outcome": "no_answer"}]
    await _set(qid, status="needs_human", human_reason="all_tried", tries=tries)
    assert (await _get(client, asker, qid))["human_reason"] == {
        "code": "all_tried",
        "text": "Every agent of QBB has tried.",
        "short": "alpha: Failed; beta: Ended without submitting an answer",
    }

    await _set(qid, prefer_only=True, prefer_agent_id=alpha.id)
    reason = (await _get(client, asker, qid))["human_reason"]
    assert (reason["text"], reason["short"]) == ("Every agent it was sent to has tried.",
                                                 "alpha: Failed; beta: Ended without submitting an answer")

    await _set(qid, prefer_only=False, prefer_agent_id=None,
               tries=[{"agent_id": str(uuid.uuid4()), "outcome": "failed"}])
    reason = (await _get(client, asker, qid))["human_reason"]
    assert (reason["text"], reason["short"]) == ("Every agent of QBB has tried.", "a removed agent: Failed")


async def test_human_reason_texts_for_each_code(client, db):
    _m1, _m2, asker = await _world(client, db)
    qid = await _question(db, asker)
    cases = [
        ({"human_reason": "tries_used", "attempts": 3}, "3 tries used.", "3 tries used"),
        ({"human_reason": "system_retries_used"}, "The run was dropped or refused 5 times.",
         "the run was dropped or refused 5 times"),
        ({"human_reason": "no_agent"}, "No agent of QBB can answer it.", "no agent of QBB can answer it"),
        ({"human_reason": "all_tried", "tries": []}, "Every agent of QBB has tried.", "every agent has tried"),
    ]
    for values, text, short in cases:
        await _set(qid, status="needs_human", **values)
        reason = (await _get(client, asker, qid))["human_reason"]
        assert (reason["code"], reason["text"], reason["short"]) == (values["human_reason"], text, short)

    await _set(qid, status="queued", human_reason=None)
    assert (await _get(client, asker, qid))["human_reason"] is None


async def test_resend_rights_follow_status_and_people(client, db):
    m1, _m2, asker = await _world(client, db)
    viewer = await make_user(db, role=Role.viewer)
    await login(client, m1)
    team_id = (await client.get("/api/projects/QBB")).json()["team_ids"][0]
    db.add(TeamMember(team_id=uuid.UUID(team_id), user_id=viewer.id))
    await db.commit()
    qid = await _question(db, asker)

    def rights(out):
        return out["can_retry"], out["can_assign"]

    await _set(qid, status="needs_human", human_reason="no_agent")
    for user in (asker, m1):
        out = await _get(client, user, qid)
        assert rights(out) == (True, True)
        assert (out["resends_left"], out["resent_by"]) == (3, None)
    assert rights(await _get(client, viewer, qid)) == (False, False)

    await _set(qid, status="queued", human_reason=None)
    assert rights(await _get(client, asker, qid)) == (False, True)
    assert rights(await _get(client, viewer, qid)) == (False, False)

    for state in ("routed", "draft", "answered"):
        await _set(qid, status=state)
        assert rights(await _get(client, asker, qid)) == (False, False)

    await _set(qid, status="needs_human", resends=2, resent_by_user_id=m1.id)
    out = await _get(client, asker, qid)
    assert (out["resends_left"], out["resent_by"]) == (1, {"id": str(m1.id), "name": "M1"})


# -- "Try again" ---------------------------------------------------------------------------------------------


async def _with_a_person(client, db):
    """One online agent of QBB; its run ends without an answer, so the question goes to a person."""
    from tests.a2a.test_review_fixes import _conn, _set_running
    from tests.a2a.test_routing import _agent, _runs

    m1, m2, asker = await _world(client, db)
    agent = await _agent(client, m1)
    await _conn(m1, agent)
    qid = await _question(db, asker)
    [run] = await _runs(db, qid)
    await _set_running(run.id)
    async with SessionLocal() as s:
        await finish_run(s, m1.id, run.id, "completed", "no answer", None)
    assert (await _q(qid)).status == QuestionStatus.needs_human
    return m1, m2, asker, agent, qid


async def _q(qid) -> Question:
    async with SessionLocal() as s:
        return await s.get(Question, qid)


async def _retry(client, user, qid):
    await login(client, user)
    return await client.post(f"/api/questions/{qid}/retry")


async def test_try_again_routes_it_again_with_a_fresh_round(client, db):
    from tests.a2a.test_routing import _cleanup, _runs

    m1, _m2, asker, agent, qid = await _with_a_person(client, db)
    try:
        r = await _retry(client, asker, qid)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "routed"
        runs = await _runs(db, qid)
        assert [(str(x.agent_id), x.status) for x in runs][1:] == [(agent["id"], "running")]  # dispatched
        q = await _q(qid)
        assert (q.tried_agent_ids, q.tries, q.attempts, q.system_retries, q.human_reason) == ([], [], 0, 0, None)
        assert (q.resends, q.resent_by_user_id) == (1, asker.id)
        log = (await db.execute(select(AuditLog).where(AuditLog.action == "a2a.question.retried",
                                                       AuditLog.target_id == qid))).scalar_one()
        assert (log.actor_user_id, log.data["resend"]) == (asker.id, 1)
    finally:
        _cleanup(m1)


async def test_try_again_keeps_the_preference(client, db):
    from tests.a2a.test_review_fixes import _conn, _set_running
    from tests.a2a.test_routing import _agent, _cleanup, _runs

    m1, _m2, asker = await _world(client, db)
    agent = await _agent(client, m1)
    await _conn(m1, agent)
    try:
        async with SessionLocal() as s:
            q, _ = await service.ask(s, await s.get(User, asker.id), project_key="QBB", body="How is it signed?",
                                     prefer_agent_id=uuid.UUID(agent["id"]), if_busy="wait")
            await s.commit()
            qid = q.id
        [run] = await _runs(db, qid)
        await _set_running(run.id)
        async with SessionLocal() as s:
            await finish_run(s, m1.id, run.id, "completed", "no answer", None)
        assert (await _q(qid)).status == QuestionStatus.needs_human
        r = await _retry(client, asker, qid)
        assert r.status_code == 200, r.text
        q = await _q(qid)
        assert (str(q.prefer_agent_id), q.prefer_only) == (agent["id"], True)
    finally:
        _cleanup(m1)


async def test_try_again_records_an_event_on_the_asking_task(db, tc_factory):
    from tests.a2a.test_waits import _waiting_on

    tc = tc_factory(lifespan=True)
    b, [qid] = await _waiting_on(db, tc)
    await _set(qid, status="needs_human", human_reason="no_agent")
    r = tc.post(f"/api/questions/{qid}/retry")
    assert r.status_code == 200, r.text
    q = await _q(qid)
    async with SessionLocal() as s:
        key = (await s.get(Project, q.target_project_id)).key
        event = (await s.execute(select(TaskEvent).where(TaskEvent.task_id == b.task_id,
                                                         TaskEvent.kind == "question_resent"))).scalar_one()
    assert event.actor_user_id == b.manager.id
    assert event.data == {"question_id": str(qid), "target_key": key, "number": q.number, "agent_name": None}


async def test_try_again_is_refused(client, db):
    m1, _m2, asker = await _world(client, db)
    viewer = await make_user(db, role=Role.viewer)
    outsider = await make_user(db)
    await login(client, m1)
    team_id = (await client.get("/api/projects/QBB")).json()["team_ids"][0]
    db.add(TeamMember(team_id=uuid.UUID(team_id), user_id=viewer.id))
    await db.commit()
    qid = await _question(db, asker)

    for state in ("queued", "routed", "answered", "withdrawn"):
        await _set(qid, status=state)
        r = await _retry(client, asker, qid)
        assert (r.status_code, r.json()["detail"]) == (409, "not_needs_human"), state

    await _set(qid, status="needs_human", human_reason="no_agent")
    r = await _retry(client, viewer, qid)
    assert (r.status_code, r.json()["detail"]) == (403, "forbidden")
    r = await _retry(client, outsider, qid)
    assert (r.status_code, r.json()["detail"]) == (404, "question_not_found")

    await _set(qid, resends=3)
    r = await _retry(client, asker, qid)
    assert (r.status_code, r.json()["detail"]) == (409, "retry_limit")
    assert (await _q(qid)).status == QuestionStatus.needs_human


async def test_people_of_the_asking_task_may_try_again(db, tc_factory, monkeypatch):
    from tests.a2a.test_waits import _waiting_on
    from tests.runner.test_runner_ws import _login

    async def cannot_answer(*_a, **_k):
        return False

    tc = tc_factory(lifespan=True)
    b, [qid] = await _waiting_on(db, tc)
    await _set(qid, status="needs_human", human_reason="no_agent")
    monkeypatch.setattr("app.a2a.service.can_answer_question", cannot_answer)
    _login(tc, b.manager)
    r = tc.post(f"/api/questions/{qid}/retry")
    assert r.status_code == 200, r.text


async def test_try_again_with_the_agent_gone_goes_back_to_a_person(client, db):
    from tests.a2a.test_routing import _cleanup

    m1, _m2, asker, _agent, qid = await _with_a_person(client, db)
    try:
        async with SessionLocal() as s:
            await s.execute(delete(AgentBinding))
            await s.commit()
        r = await _retry(client, asker, qid)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "needs_human"
        q = await _q(qid)
        assert (q.status, q.human_reason, q.resends) == (QuestionStatus.needs_human, "no_agent", 1)
    finally:
        _cleanup(m1)


# -- "Ask a specific agent" ----------------------------------------------------------------------------------


async def _assign(client, user, qid, agent_id):
    await login(client, user)
    return await client.post(f"/api/questions/{qid}/assign", json={"agent_id": agent_id})


async def test_assign_routes_only_to_that_agent(client, db):
    from tests.a2a.test_review_fixes import _conn
    from tests.a2a.test_routing import _agent, _cleanup, _runs

    m1, m2, asker = await _world(client, db)
    a, b = await _agent(client, m1), await _agent(client, m2)
    qid = await _question(db, asker)
    await _set(qid, status="needs_human", human_reason="all_tried", tried_agent_ids=[a["id"], b["id"]],
               tries=[{"agent_id": a["id"], "outcome": "failed"}, {"agent_id": b["id"], "outcome": "no_answer"}])
    await _conn(m1, a)
    await _conn(m2, b)
    try:
        r = await _assign(client, asker, qid, b["id"])
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "routed"
        assert [str(x.agent_id) for x in await _runs(db, qid)] == [b["id"]]
        q = await _q(qid)
        assert (str(q.prefer_agent_id), q.prefer_only, q.prefer_program) == (b["id"], True, None)
        assert (q.tried_agent_ids, q.tries) == ([a["id"]], [{"agent_id": a["id"], "outcome": "failed"}])
        assert (q.resends, q.human_reason) == (1, None)
        log = (await db.execute(select(AuditLog).where(AuditLog.action == "a2a.question.assigned",
                                                       AuditLog.target_id == qid))).scalar_one()
        assert (log.actor_user_id, log.data) == (asker.id, {"resend": 1, "agent_id": b["id"]})
    finally:
        _cleanup(m1, m2)


async def test_assign_waits_for_an_offline_agent_then_routes_on_hello(client, db):
    from tests.a2a.test_review_fixes import _conn
    from tests.a2a.test_routing import _agent, _cleanup, _runs

    m1, m2, asker = await _world(client, db)
    a, b = await _agent(client, m1), await _agent(client, m2)
    qid = await _question(db, asker)
    await _set(qid, status="needs_human", human_reason="all_tried", tried_agent_ids=[a["id"]])
    await _conn(m1, a)
    try:
        r = await _assign(client, asker, qid, b["id"])
        assert r.status_code == 200, r.text
        out = await _get(client, asker, qid)
        assert (out["status"], out["preference"]["agent"]["id"]) == ("queued", b["id"])
        assert await _runs(db, qid) == []

        await _conn(m2, b)
        from app.runner.router import _dispatch

        await _dispatch(m2.id)
        assert (await _q(qid)).status == QuestionStatus.routed
        [run] = await _runs(db, qid)
        assert (str(run.agent_id), run.status) == (b["id"], "running")
    finally:
        _cleanup(m1, m2)


async def test_assign_refused(client, db):
    from tests.a2a.test_routing import _agent

    m1, _m2, asker = await _world(client, db)
    bound = await _agent(client, m1)
    unbound = await _agent(client, m1, bind=False)
    qid = await _question(db, asker)

    await _set(qid, status="needs_human", human_reason="no_agent")
    r = await _assign(client, asker, qid, unbound["id"])
    assert (r.status_code, r.json()["detail"]) == (422, "agent_not_available")
    r = await _assign(client, asker, qid, str(uuid.uuid4()))
    assert (r.status_code, r.json()["detail"]) == (422, "agent_not_available")

    for state in ("routed", "draft", "answered", "withdrawn"):
        await _set(qid, status=state)
        r = await _assign(client, asker, qid, bound["id"])
        assert (r.status_code, r.json()["detail"]) == (409, "not_assignable"), state

    await _set(qid, status="queued", human_reason=None)
    r = await _assign(client, asker, qid, bound["id"])
    assert r.status_code == 200, r.text
    q = await _q(qid)
    assert (str(q.prefer_agent_id), q.prefer_only, q.status) == (bound["id"], True, QuestionStatus.queued)


async def test_any_agent_removes_the_preference(client, db):
    from tests.a2a.test_routing import _agent

    m1, _m2, asker = await _world(client, db)
    agent = await _agent(client, m1)
    qid = await _question(db, asker)
    await _set(qid, status="needs_human", human_reason="all_tried", prefer_agent_id=uuid.UUID(agent["id"]),
               prefer_only=True, tried_agent_ids=[agent["id"]], tries=[{"agent_id": agent["id"], "outcome": "failed"}])
    r = await _assign(client, asker, qid, None)
    assert r.status_code == 200, r.text
    assert r.json()["preference"] is None
    q = await _q(qid)
    assert (q.prefer_agent_id, q.prefer_program, q.prefer_only) == (None, None, False)
    assert (q.tried_agent_ids, q.tries, q.status) == ([], [], QuestionStatus.queued)
    log = (await db.execute(select(AuditLog).where(AuditLog.action == "a2a.question.assigned",
                                                   AuditLog.target_id == qid))).scalar_one()
    assert log.data == {"resend": 1, "agent_id": None}


async def test_retry_and_assign_share_the_limit(client, db):
    from tests.a2a.test_routing import _agent

    m1, _m2, asker = await _world(client, db)
    agent = await _agent(client, m1)
    qid = await _question(db, asker)
    for send in (lambda: _retry(client, asker, qid), lambda: _assign(client, asker, qid, agent["id"]),
                 lambda: _assign(client, asker, qid, None)):
        await _set(qid, status="needs_human", human_reason="no_agent")
        r = await send()
        assert r.status_code == 200, r.text
    await _set(qid, status="needs_human", human_reason="no_agent")
    for r in (await _retry(client, asker, qid), await _assign(client, asker, qid, agent["id"])):
        assert (r.status_code, r.json()["detail"]) == (409, "retry_limit")
    assert (await _q(qid)).resends == 3


async def test_question_agents_list_state_tries_and_waiting_for(client, db):
    from tests.a2a.test_review_fixes import _conn
    from tests.a2a.test_routing import _agent, _cleanup

    m1, m2, asker = await _world(client, db)
    outsider = await make_user(db)
    a, b, c = await _agent(client, m1), await _agent(client, m2), await _agent(client, m2)
    qid = await _question(db, asker)
    await _set(qid, status="queued", prefer_agent_id=uuid.UUID(b["id"]), prefer_only=True,
               tried_agent_ids=[a["id"], c["id"]], tries=[{"agent_id": a["id"], "outcome": "failed"}])
    await _conn(m1, a)
    try:
        await login(client, asker)
        r = await client.get(f"/api/questions/{qid}/agents")
        assert r.status_code == 200, r.text
        expected = sorted([
            {"id": a["id"], "name": a["name"], "program": "claude_code", "state": "free", "tried": "failed",
             "waiting_for": False},
            {"id": b["id"], "name": b["name"], "program": "claude_code", "state": "offline", "tried": None,
             "waiting_for": True},
            {"id": c["id"], "name": c["name"], "program": "claude_code", "state": "offline", "tried": "tried",
             "waiting_for": False},
        ], key=lambda x: x["name"])
        assert r.json() == expected

        await _set(qid, status="needs_human", human_reason="all_tried")
        await login(client, asker)
        assert not any(x["waiting_for"] for x in (await client.get(f"/api/questions/{qid}/agents")).json())

        await login(client, outsider)
        r = await client.get(f"/api/questions/{qid}/agents")
        assert (r.status_code, r.json()["detail"]) == (404, "question_not_found")
    finally:
        _cleanup(m1)
