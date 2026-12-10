"""The asker hears when a question they asked from the web or an IDE is answered (MC-344); a run's question is
delivered to its task instead, and nobody is told about their own answer."""

import uuid

from sqlalchemy import select

from app.a2a import service
from app.a2a.models import Question
from app.core.db import SessionLocal
from app.notifications.models import DEFAULT_PREFS, Kind, Notification
from tests.a2a.test_ask import _ask as _web_ask
from tests.a2a.test_ask import _world
from tests.mcp.test_a2a_tools import _ask as _mcp_ask
from tests.mcp.test_a2a_tools import _target
from tests.mcp.test_workflow_tools import _personal, _run_token
from tests.workflow.test_engine import _started


async def _answered_rows() -> list[Notification]:
    async with SessionLocal() as s:
        return list((await s.execute(
            select(Notification).where(Notification.kind == Kind.question_answered))).scalars())


async def _answer_as(member, question_id) -> None:
    async with SessionLocal() as s:
        user = await s.get(type(member), member.id)
        q = await service.lock_question(s, uuid.UUID(str(question_id)))
        await service.answer_by_human(s, user, q, answer_md="HMAC over the body.")
        await s.commit()


async def test_web_question_answered_notifies_asker(client_factory, db):
    asker, _member, _outsider, a, b, _c = await _world(client_factory, db)
    q = (await _web_ask(a)).json()["question"]
    r = await b.post(f"/api/questions/{q['id']}/answer", json={"answer_md": "HMAC over the body."})
    assert r.status_code == 200, r.text
    [n] = await _answered_rows()
    assert (n.user_id, n.title, n.body, n.link) == (
        asker.id, "QBB-Q1 was answered", "What payload does /orders/sync send?", f"/questions/{q['id']}")
    assert n.project_id is None and n.task_id is None


async def test_ide_question_answered_notifies_asker(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    await _started(db, tc)
    member, _mc = await _target(db, client_factory)
    err, out = await _mcp_ask(tc, _personal(tc))
    assert not err, out
    await _answer_as(member, out["question_id"])
    asker_id = (await db.execute(select(Question.asked_by_user_id))).scalar_one()
    [n] = await _answered_rows()
    assert (n.user_id, n.title, n.link) == (asker_id, "QBB-Q1 was answered", f"/questions/{out['question_id']}")


async def test_agent_question_answered_does_not_notify(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    _b, run = await _started(db, tc)
    member, _mc = await _target(db, client_factory)
    err, out = await _mcp_ask(tc, await _run_token(run))
    assert not err, out
    await _answer_as(member, out["question_id"])
    assert await _answered_rows() == []


async def test_self_answer_does_not_notify(client_factory, db):
    _asker, member, _outsider, _a, b, _c = await _world(client_factory, db)
    q = (await _web_ask(b)).json()["question"]  # the member asks their own project, then answers it
    r = await b.post(f"/api/questions/{q['id']}/answer", json={"answer_md": "Found it myself."})
    assert r.status_code == 200, r.text
    assert (await db.execute(select(Question.asked_by_user_id))).scalar_one() == member.id
    assert await _answered_rows() == []


def test_default_prefs_email_off():
    assert DEFAULT_PREFS[Kind.question_answered] == (True, False, False, False)
