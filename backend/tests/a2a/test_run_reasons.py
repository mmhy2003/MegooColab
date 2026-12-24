"""An answering run that gave no answer keeps why (MC-367): a denied tool command, a model error."""

from app.agent_runs.service import finish_run
from app.core.db import SessionLocal
from tests.a2a.test_routing import _agent, _cleanup, _question, _runs, _world


async def _finished_answering_run(client, db, outcome, error):
    from tests.a2a.test_review_fixes import _conn, _set_running  # that module imports test_routing

    m1, _m2, asker = await _world(client, db)
    a1 = await _agent(client, m1)
    await _conn(m1, a1)
    try:
        qid = await _question(db, asker)
        [run] = await _runs(db, qid)
        await _set_running(run.id)
        async with SessionLocal() as s:
            await finish_run(s, m1.id, run.id, outcome, "", error)
        [run] = await _runs(db, qid)
        return run
    finally:
        _cleanup(m1)


async def test_completed_answering_run_keeps_tool_denied(client, db):
    run = await _finished_answering_run(client, db, "completed", "tool_denied:eval")
    assert (run.status, run.reason) == ("completed", "tool_denied:eval")


async def test_completed_answering_run_drops_other_errors(client, db):
    run = await _finished_answering_run(client, db, "completed", "tool_denied:rm")
    assert (run.status, run.reason) == ("completed", None)


async def test_model_error_is_kept(client, db):
    run = await _finished_answering_run(client, db, "failed", "model_error")
    assert (run.status, run.reason) == ("failed", "model_error")


async def test_completed_task_run_ignores_tool_denied(client, db):
    from tests.agent_runs.test_updates import _row, _running

    me, _agent_out, [run_id] = await _running(client, db)
    await finish_run(db, me.id, run_id, "completed", "done", "tool_denied:eval")
    run = await _row(db, run_id)
    assert (run.status, run.reason) == ("completed", None)
