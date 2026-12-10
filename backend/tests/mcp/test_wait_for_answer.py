"""wait_for_answer: an IDE agent holds one call until its question is answered, handed to a person, withdrawn,
or the time runs out (MC-344)."""

import asyncio
import time
import uuid

from app.a2a import service
from app.a2a.models import Question
from app.core.db import SessionLocal
from tests.factories import login, make_user
from tests.mcp.test_a2a_tools import _ask, _target
from tests.mcp.test_workflow_tools import _personal, _run_token, _tool
from tests.workflow.test_engine import _started


async def _asked(db, tc, client_factory):
    """An IDE question to QBB from the PAY manager's personal token: (token, question id, QBB member's client)."""
    await _started(db, tc)
    _member, mc = await _target(db, client_factory)
    token = _personal(tc)
    err, out = await _ask(tc, token)
    assert not err, out
    return token, out["question_id"], mc


async def _held(tc, token, qid, after, timeout_seconds=10):
    """Runs wait_for_answer in a thread while `after` acts half a second later; (is_error, payload, seconds)."""

    async def act():
        await asyncio.sleep(0.5)
        await after()

    start = time.monotonic()
    (err, out), _ = await asyncio.gather(
        asyncio.to_thread(_tool, tc, token, "wait_for_answer", question_id=qid, timeout_seconds=timeout_seconds),
        act(),
    )
    return err, out, time.monotonic() - start


async def test_returns_on_answer(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, mc = await _asked(db, tc, client_factory)

    async def answer():
        r = await mc.post(f"/api/questions/{qid}/answer", json={"answer_md": "Signed with HMAC."})
        assert r.status_code == 200, r.text

    err, out, elapsed = await _held(tc, token, qid, answer)
    assert not err, out
    assert (out["status"], out["answer_md"], out["ref"]) == ("answered", "Signed with HMAC.", "QBB-Q1")
    assert elapsed < 5


async def test_returns_on_needs_human(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, _mc = await _asked(db, tc, client_factory)

    async def give_up():
        async with SessionLocal() as s:
            q = await s.get(Question, uuid.UUID(qid))
            q.status = "needs_human"
            await service.notify(s, q)
            await s.commit()

    err, out, elapsed = await _held(tc, token, qid, give_up)
    assert not err and out["status"] == "needs_human", out
    assert elapsed < 5


async def test_returns_on_withdrawal(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, _mc = await _asked(db, tc, client_factory)

    async def withdraw():
        err, out = await asyncio.to_thread(_tool, tc, token, "withdraw_question", question_id=qid)
        assert not err, out

    err, out, elapsed = await _held(tc, token, qid, withdraw)
    assert not err and out["status"] == "withdrawn", out
    assert elapsed < 5


async def test_returns_at_once_when_settled(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, mc = await _asked(db, tc, client_factory)
    r = await mc.post(f"/api/questions/{qid}/answer", json={"answer_md": "Signed with HMAC."})
    assert r.status_code == 200, r.text
    start = time.monotonic()
    err, out = _tool(tc, token, "wait_for_answer", question_id=qid, timeout_seconds=10)
    assert not err and out["status"] == "answered", out
    assert time.monotonic() - start < 2


async def test_timeout_returns_open_status(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, _mc = await _asked(db, tc, client_factory)
    start = time.monotonic()
    err, out = _tool(tc, token, "wait_for_answer", question_id=qid, timeout_seconds=1)
    assert not err and out["status"] in ("queued", "routed"), out
    assert time.monotonic() - start >= 1


async def test_invalid_timeout(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    token, qid, _mc = await _asked(db, tc, client_factory)
    for seconds in (0, 121):
        err, text = _tool(tc, token, "wait_for_answer", question_id=qid, timeout_seconds=seconds)
        assert err and "invalid_input" in text, (seconds, text)


async def test_unreadable_question(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    _token, qid, _mc = await _asked(db, tc, client_factory)
    outsider = await make_user(db, name="Outsider")
    oc = client_factory()
    await login(oc, outsider)
    r = await oc.post("/api/tokens", json={"name": "my ide", "scopes": ["mcp"]})
    assert r.status_code == 201, r.text
    for question_id in (qid, str(uuid.uuid4()), "not-a-uuid"):
        err, text = _tool(tc, r.json()["secret"], "wait_for_answer", question_id=question_id, timeout_seconds=1)
        assert err and "question_not_found" in text, (question_id, text)


async def test_refused_in_runs(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    _b, run = await _started(db, tc)
    await _target(db, client_factory)
    token = await _run_token(run)
    err, out = await _ask(tc, token)
    assert not err, out
    err, text = _tool(tc, token, "wait_for_answer", question_id=out["question_id"], timeout_seconds=1)
    assert err and "not_allowed_in_role" in text


async def test_ask_project_from_ide_returns_next_line(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    await _started(db, tc)
    await _target(db, client_factory)
    err, out = await _ask(tc, _personal(tc), wait=True)
    assert not err, out
    assert out["next"] == "Call wait_for_answer(question_id) to get the answer, or get_question later."


async def test_ask_project_from_run_has_no_next_line(db, tc_factory, client_factory):
    tc = tc_factory(lifespan=True)
    _b, run = await _started(db, tc)
    await _target(db, client_factory)
    err, out = await _ask(tc, await _run_token(run))
    assert not err, out
    assert "next" not in out
