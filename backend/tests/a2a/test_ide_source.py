"""Where a question came from (MC-344): `agent` from a run, `web` from the app, `ide` from a personal token."""

from sqlalchemy import select

from app.a2a import service
from app.a2a.models import Question
from app.a2a.prompts import answer_prompt
from app.audit.models import AuditLog
from app.core.db import SessionLocal
from tests.a2a.test_ask import _ask as _web_ask
from tests.a2a.test_ask import _world
from tests.a2a.test_routing import _agent, _cleanup, _online, _runs
from tests.a2a.test_routing import _world as _routing_world
from tests.mcp.test_a2a_tools import _ask as _mcp_ask
from tests.mcp.test_a2a_tools import _target
from tests.mcp.test_workflow_tools import _personal, _run_token
from tests.workflow.test_engine import _started


async def _asked_sources(db) -> list[str]:
    rows = (await db.execute(select(AuditLog).where(AuditLog.action == "a2a.question.asked"))).scalars().all()
    return [r.data["source"] for r in rows]


async def test_web_ask_records_source_web(client_factory, db):
    *_users, a, _b, _c = await _world(client_factory, db)
    r = await _web_ask(a)
    assert r.status_code == 201, r.text
    assert r.json()["question"]["source"] == "web"
    assert (await db.execute(select(Question.source))).scalar_one() == "web"
    assert await _asked_sources(db) == ["web"]


async def test_mcp_ask_with_personal_token_is_ide(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    await _started(db, tc)
    await _target(db, client_factory)
    err, out = await _mcp_ask(tc, _personal(tc))
    assert not err, out
    assert (await db.execute(select(Question.source))).scalar_one() == "ide"
    assert await _asked_sources(db) == ["ide"]


async def test_mcp_ask_from_run_is_agent(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    _b, run = await _started(db, tc)
    await _target(db, client_factory)
    err, out = await _mcp_ask(tc, await _run_token(run))
    assert not err, out
    assert (await db.execute(select(Question.source))).scalar_one() == "agent"
    assert await _asked_sources(db) == ["agent"]


def test_answer_prompt_names_the_ide_asker():
    q = Question(number=3, title="How signed?", body="b", context="", source="ide")
    text = answer_prompt(q, "QBB", asker_name="Ada  <b>")
    line = "Asked from Ada &lt;b&gt;'s IDE, outside a MegooColab run."
    assert f"\n\n{line}\n\n## Question QBB-Q3\n" in text
    assert "IDE" not in answer_prompt(q, "QBB")  # no name, no line
    q.source = "web"
    assert "IDE" not in answer_prompt(q, "QBB", asker_name="Ada")


async def test_routed_ide_question_prompt_names_the_asker(client, db):
    m1, _m2, asker = await _routing_world(client, db)
    await _online(m1, await _agent(client, m1))
    async with SessionLocal() as s:
        user = await s.get(type(asker), asker.id)
        q, _ = await service.ask(s, user, project_key="QBB", body="How is sync signed?", source="ide")
        await s.commit()  # ask routes it: the online member's agent gets the run
    [run] = await _runs(db, q.id)
    assert "Asked from Asker's IDE, outside a MegooColab run." in run.prompt
    _cleanup(m1)


async def test_ide_question_counts_against_open_cap(db, tc_factory, client_factory, monkeypatch):
    monkeypatch.setattr(service, "OPEN_QUESTION_CAP", 1)
    tc = tc_factory(lifespan=True)
    await _started(db, tc)
    await _target(db, client_factory)
    token = _personal(tc)
    err, out = await _mcp_ask(tc, token)
    assert not err, out
    err, text = await _mcp_ask(tc, token)
    assert err and "too_many_open_questions" in text
