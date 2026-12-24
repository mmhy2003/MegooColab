"""The question's run log (MC-367): what each run of the round did, in plain words, while the question is open."""

import uuid

import pytest

from app.agents.models import Agent
from tests.a2a.test_resend import _get, _set
from tests.a2a.test_routing import _question, _world

SENTENCES = [
    ({"outcome": "no_answer", "reason": "tool_denied:eval", "detail": "eval"},
     "Couldn't call MegooColab's tools (eval denied)."),
    ({"outcome": "no_answer", "reason": "tool_denied:mcp-megoocolab", "detail": "mcp-megoocolab"},
     "Couldn't call MegooColab's tools (mcp-megoocolab denied)."),
    ({"outcome": "no_answer", "reason": None, "detail": None}, "Ended without submitting an answer."),
    ({"outcome": "failed", "reason": "model_error", "detail": "venice/deepseek"},
     "Its model returned nothing (venice/deepseek)."),
    ({"outcome": "failed", "reason": "model_error", "detail": None},
     "Its model returned nothing (its program's default model)."),
    ({"outcome": "failed", "reason": "timeout", "detail": None}, "Failed (timeout)."),
    ({"outcome": "failed", "reason": None, "detail": None}, "Failed."),
    ({"outcome": "system", "reason": "git_state_unreadable", "counted": False},
     "Refused before starting: the worktree's git state could not be checked."),
    ({"outcome": "system", "reason": "worktree_failed", "counted": False},
     "Refused before starting: the worktree could not be prepared."),
    ({"outcome": "system", "reason": "files_failed", "counted": False},
     "Refused before starting: the run's files could not be written."),
    ({"outcome": "system", "reason": "adapter_start_failed", "counted": False},
     "Refused before starting: the agent's program could not be started."),
    ({"outcome": "system", "reason": "runner_disconnected", "counted": False}, "The runner dropped the run."),
    ({"outcome": "stopped"}, "Was stopped by its owner."),
    ({"outcome": "rejected"}, "Had its draft rejected."),
    ({"outcome": "violation"}, "Changed files in a read-only session."),
]


async def _agent(db, owner, name="alpha", program="omp"):
    agent = Agent(owner_id=owner.id, name=name, program=program)
    db.add(agent)
    await db.commit()
    return agent


@pytest.mark.parametrize(("entry", "text"), SENTENCES)
async def test_every_sentence(client, db, entry, text):
    m1, _m2, asker = await _world(client, db)
    alpha = await _agent(db, m1)
    qid = await _question(db, asker)
    await _set(qid, status="needs_human", human_reason="all_tried", tries=[{"agent_id": str(alpha.id), **entry}])
    [row] = (await _get(client, asker, qid))["run_log"]
    assert (row["agent"], row["program"], row["text"]) == ("alpha", "omp", text)


async def test_tags(client, db):
    m1, m2, asker = await _world(client, db)
    alpha = await _agent(db, m1)
    beta = await _agent(db, m2, name="beta", program="claude_code")
    qid = await _question(db, asker)
    tries = [
        {"agent_id": str(beta.id), "outcome": "system", "reason": "git_state_unreadable", "counted": False},
        {"agent_id": str(beta.id), "outcome": "system", "reason": "runner_disconnected", "counted": False},
        {"agent_id": str(alpha.id), "outcome": "failed"},  # an old entry: no `counted`, a try
    ]
    await _set(qid, status="queued", tries=tries)
    log = (await _get(client, asker, qid))["run_log"]
    assert [(r["agent"], r["counted"], r["retry"]) for r in log] == [
        ("beta", False, 1), ("beta", False, 2), ("alpha", True, None),
    ]


async def test_run_log_only_while_open(client, db):
    m1, _m2, asker = await _world(client, db)
    alpha = await _agent(db, m1)
    qid = await _question(db, asker)
    tries = [{"agent_id": str(alpha.id), "outcome": "no_answer", "counted": True}]
    for status in ("queued", "routed", "needs_human"):
        await _set(qid, status=status, tries=tries)
        assert [r["text"] for r in (await _get(client, asker, qid))["run_log"]] == [
            "Ended without submitting an answer."], status
    for status in ("answered", "withdrawn"):
        await _set(qid, status=status, tries=tries)
        assert (await _get(client, asker, qid))["run_log"] == [], status


async def test_a_removed_agent(client, db):
    _m1, _m2, asker = await _world(client, db)
    qid = await _question(db, asker)
    await _set(qid, status="needs_human", human_reason="all_tried",
               tries=[{"agent_id": str(uuid.uuid4()), "outcome": "failed", "counted": True}])
    [row] = (await _get(client, asker, qid))["run_log"]
    assert row == {"agent": "a removed agent", "program": None, "text": "Failed.", "counted": True, "retry": None}
