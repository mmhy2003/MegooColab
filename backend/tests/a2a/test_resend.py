"""Re-sending a question that went to a person (MC-322): why it went there, and who may send it back."""

import uuid

from sqlalchemy import update

from app.a2a.models import Question
from app.agents.models import Agent
from app.auth.models import Role
from app.core.db import SessionLocal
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
        "text": "Every agent of QBB has tried: alpha failed, beta gave no answer.",
        "short": "alpha failed, beta gave no answer",
    }

    await _set(qid, prefer_only=True, prefer_agent_id=alpha.id)
    reason = (await _get(client, asker, qid))["human_reason"]
    assert reason["text"] == "Every agent it was sent to has tried: alpha failed, beta gave no answer."

    await _set(qid, prefer_only=False, prefer_agent_id=None,
               tries=[{"agent_id": str(uuid.uuid4()), "outcome": "failed"}])
    reason = (await _get(client, asker, qid))["human_reason"]
    assert (reason["text"], reason["short"]) == ("Every agent of QBB has tried: a removed agent failed.",
                                                 "a removed agent failed")


async def test_human_reason_texts_for_each_code(client, db):
    _m1, _m2, asker = await _world(client, db)
    qid = await _question(db, asker)
    cases = [
        ({"human_reason": "tries_used", "attempts": 3}, "3 tries used.", "3 tries used"),
        ({"human_reason": "system_retries_used"}, "The runner kept dropping the run (5 system retries).",
         "the runner kept dropping the run"),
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
