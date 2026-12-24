"""Routing questions to answering sessions (A2A-2, A2A-5).

Runner connections live in the API process, so routing runs there too: when a question is asked, when a runner
reports its agents, when an answering run ends, and on a 60-second loop started with the app.
"""

import asyncio
import contextlib
import logging
import uuid
from datetime import timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2a import prompts
from app.a2a.models import HumanReason, Question, QuestionStatus
from app.agent_runs.models import ACTIVE_STATUSES, AgentRun, RunStatus
from app.agent_runs.tokens import issue_run_token
from app.agents.models import Agent, AgentBinding, AgentProgram
from app.agents.service import owner_can_access
from app.audit import service as audit
from app.auth.models import User
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.projects.models import Project
from app.runner.protocol import McpAccess, RunTask
from app.runner.registry import OMP_CAPABILITY, WORKFLOW_CAPABILITY, registry

log = logging.getLogger(__name__)

ROUTE_LIMIT = 50
MAX_ATTEMPTS = 3
RESEND_LIMIT = 3  # re-sends per question, "Try again" and "Ask a specific agent" together
SYSTEM_RETRY_CAP = 5  # system retries in a round before the question goes to a person
# a failed run's reasons that are the runner's or the connection's, not the agent's
# the runner refused the run before the agent got its prompt (MC-367 reverses MC-322 here: not the agent's try)
PRE_START_FAILURES = frozenset({"git_state_unreadable", "files_failed", "adapter_start_failed", "worktree_failed"})
SYSTEM_FAILURES = frozenset({"runner_disconnected", "busy", "shutting_down"}) | PRE_START_FAILURES
ROUTE_SECONDS = 60
# an answering run still queued this long on an agent that is not available is given up (another agent tries)
STALE_QUEUED_SECONDS = 300


class NotSupported(Exception):
    """The run cannot be started (its question or binding is gone)."""


def run_ending(run: AgentRun) -> str:
    """How an answering run that left its question unanswered ended: "system" (not a try), or a try's outcome
    ("violation", "failed", "stopped", "no_answer"). A read-only violation is always a try."""
    from app.workflow.engine import _git_changed  # local: the engine imports the run service

    if _git_changed(run):
        return "violation"
    if run.status == RunStatus.failed:
        return "system" if run.reason in SYSTEM_FAILURES else "failed"
    if run.status == RunStatus.cancelled:
        return "stopped" if run.cancelled_by is not None else "system"  # stale release, revoked runner, deactivated owner
    return "no_answer"


def record_entry(q: Question, agent_id: uuid.UUID, outcome: str, *, reason: str | None = None,
                 detail: str | None = None, counted: bool = True) -> None:
    """One ended run of the round: a try (counted) or a system retry."""
    entry = {"agent_id": str(agent_id), "outcome": outcome, "reason": reason, "detail": detail, "counted": counted}
    q.tries = [*(q.tries or []), entry]


def record_try(q: Question, agent_id: uuid.UUID, outcome: str, reason: str | None = None,
               detail: str | None = None) -> None:
    aid = str(agent_id)
    if aid not in (q.tried_agent_ids or []):
        q.tried_agent_ids = [*(q.tried_agent_ids or []), aid]
    record_entry(q, agent_id, outcome, reason=reason, detail=detail)


def counted_tries(q: Question) -> list[dict]:
    """The round's tries, without its system retries; an entry from before MC-367 (no "counted") is a try."""
    return [t for t in q.tries or [] if t.get("counted", True)]


def _entry_detail(run: AgentRun, agent: Agent | None) -> str | None:
    """What the entry's sentence names besides the reason: the denied path, or the model that errored."""
    reason = run.reason or ""
    if reason.startswith("tool_denied:"):
        return reason.removeprefix("tool_denied:")
    if reason == "model_error":
        return agent.model if agent else None
    return None


def preferred(q: Question, agent: Agent) -> bool:
    """The asker's choice: the agent they picked, or their program's agents; with no choice, any agent."""
    if q.prefer_agent_id is not None:
        return agent.id == q.prefer_agent_id
    if q.prefer_program is not None:
        return agent.program == q.prefer_program
    return True


async def candidates(db: AsyncSession, q: Question) -> list[Agent]:
    """Bound agents of the target project's members, on a live runner that can run answering sessions, with a
    free slot, not tried for this question; the asker's choice first (only it, when the question waits for it),
    then the agents whose owner ticked "Answers questions first", then the least busy."""
    tried = {uuid.UUID(t) for t in q.tried_agent_ids or []}
    agents = (
        await db.execute(
            select(Agent)
            .join(AgentBinding, AgentBinding.agent_id == Agent.id)
            .where(AgentBinding.project_id == q.target_project_id, owner_can_access(q.target_project_id))
        )
    ).scalars().all()
    out: list[tuple[bool, bool, int, uuid.UUID, Agent]] = []
    for a in agents:
        if a.id in tried or not registry.is_available(a.id) or registry.answers_blocked(a.id):
            continue
        if q.prefer_only and not preferred(q, a):
            continue
        if not registry.agent_supports(a.id, WORKFLOW_CAPABILITY):
            continue
        if a.program == AgentProgram.omp and not registry.agent_supports(a.id, OMP_CAPABILITY):
            continue  # its run would wait for a runner that can start OMP, and the question with it
        running = await active_runs(db, a.id)
        if running >= a.max_concurrent_runs:
            continue
        out.append((not preferred(q, a), not a.answers_first, running, a.id, a))
    return [a for *_, a in sorted(out, key=lambda t: (t[0], t[1], t[2], str(t[3])))]


async def active_runs(db: AsyncSession, agent_id: uuid.UUID) -> int:
    return await db.scalar(
        select(func.count()).select_from(AgentRun).where(AgentRun.agent_id == agent_id,
                                                         AgentRun.status.in_(ACTIVE_STATUSES))
    )


async def agent_state(db: AsyncSession, a: Agent) -> str:
    """"free", "busy" or "offline", as askers and the picker see an agent."""
    online = registry.is_available(a.id) and registry.agent_supports(a.id, WORKFLOW_CAPABILITY)
    if not online or registry.answers_blocked(a.id):  # it can't answer: to askers it is as good as offline
        return "offline"
    return "busy" if await active_runs(db, a.id) >= a.max_concurrent_runs else "free"


async def _claim_slot(db: AsyncSession, found: list[Agent]) -> Agent | None:
    """The first candidate that still has a free slot once its row is locked: a concurrent pass for another
    question waits here until this one commits, then counts the run this one queued."""
    for a in found:
        # NO KEY UPDATE: route passes queue behind each other, run inserts (a key share on the agent) do not
        await db.execute(select(Agent.id).where(Agent.id == a.id).with_for_update(key_share=True))
        if await active_runs(db, a.id) < a.max_concurrent_runs:
            return a
    return None


async def _untried_bound(db: AsyncSession, q: Question) -> bool:
    """Is any agent bound to the project, whatever its state, still untried for this question? Only the asker's
    choice counts when the question waits for it."""
    tried = {uuid.UUID(t) for t in q.tried_agent_ids or []}
    agents = (
        await db.execute(
            select(Agent)
            .join(AgentBinding, AgentBinding.agent_id == Agent.id)
            .where(AgentBinding.project_id == q.target_project_id, owner_can_access(q.target_project_id))
        )
    ).scalars().all()
    return any(a.id not in tried and (not q.prefer_only or preferred(q, a)) for a in agents)


async def _to_human(db: AsyncSession, q: Question, reason: HumanReason) -> None:
    """The question goes to a person: why, the live views, and both notices (sent again after a re-send)."""
    if q.resends:
        q.waiting_notified_at = None
        q.asker_human_notified_at = None
    q.status = QuestionStatus.needs_human
    q.human_reason = reason
    await db.flush()
    from app.a2a.service import notify, notify_waiting

    await notify(db, q)
    await notify_waiting(db, q)
    from app.a2a import waits  # local: waits imports the engine

    await waits.notify_asker(db, q, "human")  # the asking task waits on a person now


async def _earlier(db: AsyncSession, q: Question) -> list[Question]:
    from app.a2a.service import follow_up_chain  # local: the service imports this module

    return await follow_up_chain(db, q)


async def route_question(db: AsyncSession, question_id: uuid.UUID,
                         skip_agent_id: uuid.UUID | None = None) -> AgentRun | None:
    """Queues an answering run on the best candidate, leaving out `skip_agent_id` for this pass (it may answer on
    the next one). The caller commits, then dispatches (DISPATCH_KEY)."""
    q = (
        await db.execute(
            select(Question).where(Question.id == question_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if q is None or q.status != QuestionStatus.queued:
        return None
    found = [a for a in await candidates(db, q) if a.id != skip_agent_id]
    agent = await _claim_slot(db, found)
    if agent is None:
        if (q.tried_agent_ids or q.system_retries or q.resends) and not await _untried_bound(db, q):
            # every agent that could answer has tried (or had a draft rejected), or none is left: ask a human (A2A-5)
            await _to_human(db, q, HumanReason.all_tried if q.tried_agent_ids else HumanReason.no_agent)
        return None  # otherwise it waits for a runner
    project = await db.get(Project, q.target_project_id)
    asker = await db.get(User, q.asked_by_user_id) if q.source == "ide" and q.asked_by_user_id else None
    run = AgentRun(
        question_id=q.id, agent_id=agent.id, requested_by=q.asked_by_user_id or agent.owner_id,
        policy="read_only", prompt=prompts.answer_prompt(q, project.key, await _earlier(db, q),
                                                         asker_name=asker.name if asker else None),
    )
    db.add(run)
    q.status = QuestionStatus.routed
    await db.flush()
    from app.workflow import engine  # local: the engine imports the run service

    db.info.setdefault(engine._DISPATCH_KEY, set()).add(agent.owner_id)  # sent after the caller commits
    from app.a2a.service import (
        notify,  # local: the service imports this module's callers
    )

    await notify(db, q)
    return run


async def route_queued(db: AsyncSession) -> int:
    ids = (
        await db.execute(
            select(Question.id).where(Question.status == QuestionStatus.queued)
            .order_by(Question.created_at).limit(ROUTE_LIMIT)
        )
    ).scalars().all()
    routed = 0
    for qid in ids:
        if await route_question(db, qid) is not None:
            routed += 1
    return routed


async def release_stale(db: AsyncSession) -> None:
    """Answering runs queued for a while on an agent that is not available (its runner went away before the
    run was sent) are cancelled, so their question moves on to another agent (A2A-5)."""
    from app.agent_runs.service import (  # local: the run service imports this module
        _lock_run,
        _transition,
    )

    cutoff = func.now() - timedelta(seconds=STALE_QUEUED_SECONDS)
    rows = (
        await db.execute(
            select(AgentRun.id, AgentRun.question_id, AgentRun.agent_id, Agent.owner_id)
            .join(Agent, Agent.id == AgentRun.agent_id)
            .where(AgentRun.question_id.is_not(None), AgentRun.status == RunStatus.queued,
                   AgentRun.created_at < cutoff)
            .order_by(AgentRun.created_at)
        )
    ).all()
    for run_id, question_id, agent_id, owner_id in rows:
        if registry.is_available(agent_id):
            continue
        # the question before the run: the order of a human answer or a withdrawal
        await db.execute(select(Question.id).where(Question.id == question_id).with_for_update())
        run = await _lock_run(db, run_id)
        if run is not None and run.status == RunStatus.queued:
            await _transition(db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id,
                              reason="agent_unavailable")


async def route_and_dispatch() -> None:
    """The loop's pass: give up stale runs, route queued questions, and send queued answering runs to every
    connected owner (a run left queued when its send failed, or routed where nobody dispatched it)."""
    from app.agent_runs.service import dispatch_pending
    from app.workflow import engine  # local: the engine imports the run service

    async with SessionLocal() as db:
        await release_stale(db)
        await route_queued(db)
        await engine.dispatch_queued(db)
        await db.commit()
        owners = (
            await db.execute(
                select(Agent.owner_id).join(AgentRun, AgentRun.agent_id == Agent.id)
                .where(AgentRun.question_id.is_not(None), AgentRun.status == RunStatus.queued).distinct()
            )
        ).scalars().all()
    for owner_id in sorted(owners):
        if not registry.conns_for_user(owner_id):
            continue
        async with SessionLocal() as s:
            await dispatch_pending(s, owner_id)
            await s.commit()
    from app.a2a import waits  # local: waits imports the engine

    for step in (waits.resume_settled, waits.notify_slow):  # one failing must not stop the other
        try:
            await step()  # waiting tasks whose answers have all arrived pick up again; slow answers are told
        except Exception:
            log.exception("question routing: %s failed", step.__name__)


_wake: asyncio.Event | None = None


def wake() -> None:
    """Run the loop's next pass now (an answer a waiting task needs was committed)."""
    if _wake is not None:
        with contextlib.suppress(RuntimeError):  # another event loop (tests): the next pass finds it anyway
            _wake.set()


async def route_loop(stop: asyncio.Event) -> None:
    global _wake
    _wake = asyncio.Event()
    while not stop.is_set():
        _wake.clear()
        try:
            await route_and_dispatch()
        except Exception:
            log.exception("question routing failed")
        stop_wait, wake_wait = asyncio.create_task(stop.wait()), asyncio.create_task(_wake.wait())
        with contextlib.suppress(TimeoutError):
            await asyncio.wait({stop_wait, wake_wait}, timeout=ROUTE_SECONDS, return_when=asyncio.FIRST_COMPLETED)
        for t in (stop_wait, wake_wait):
            t.cancel()


async def start_fields(db: AsyncSession, run: AgentRun) -> tuple[RunTask, str, dict]:
    """(RunTask, local_path, v2 fields) for an answering run's run_start: read-only, a synthetic task key
    `<TARGET>-Q<n>` (its own worktree and branch on the runner), and the run's MCP token."""
    q = await db.get(Question, run.question_id)
    if q is None:
        raise NotSupported("question_gone")
    project = await db.get(Project, q.target_project_id)
    owner_id = await db.scalar(select(Agent.owner_id).where(Agent.id == run.agent_id))
    local_path = await db.scalar(
        select(AgentBinding.local_path).where(
            AgentBinding.agent_id == run.agent_id, AgentBinding.project_id == q.target_project_id
        )
    )
    if local_path is None:
        raise NotSupported("agent_not_bound")
    allowed = await db.scalar(select(Agent.id).where(Agent.id == run.agent_id, owner_can_access(project.id)))
    if allowed is None or owner_id is None:
        raise NotSupported("owner_lost_access")
    task = RunTask(key=f"{project.key}-Q{q.number}", title=q.title, description_md="", project_key=project.key)
    fields = {
        "role": "answer",
        "mcp": McpAccess(url=get_settings().public_url.rstrip("/") + "/api/mcp", token=issue_run_token(run)),
    }
    return task, local_path, fields


async def on_answer_run_finished(db: AsyncSession, run: AgentRun) -> None:
    """An answering run ended. If it left its question still routed (no answer: failed, cancelled, or done
    without submit_answer), the question goes back to the queue: after an infrastructure failure as a system retry
    (at most SYSTEM_RETRY_CAP), otherwise as a try that excludes the agent (at most MAX_ATTEMPTS)."""
    q = (
        await db.execute(
            select(Question).where(Question.id == run.question_id).with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if q is None:
        return
    ending = run_ending(run)
    if ending == "violation":
        # R1: a read-only answering session changed the repository; its draft is not to be trusted
        await audit.record(db, "a2a.answer.enforcement_violation", actor_id=None, target_type="question",
                           target_id=q.id, data={"run_id": str(run.id), "agent_id": str(run.agent_id)})
        if q.status == QuestionStatus.draft and q.draft_agent_id == run.agent_id:
            q.draft_md, q.draft_citations, q.draft_agent_id = None, [], None
            q.redacted = False
            q.status = QuestionStatus.routed  # unanswered: retried below like a run that gave no answer
    if q.status != QuestionStatus.routed:
        return
    still = await db.scalar(
        select(AgentRun.id).where(AgentRun.question_id == q.id, AgentRun.id != run.id,
                                  AgentRun.status.in_(ACTIVE_STATUSES)).limit(1)
    )
    if still is not None:
        return
    from app.a2a.service import notify  # local: the service imports this module

    if ending == "system":
        record_entry(q, run.agent_id, "system", reason=run.reason, counted=False)
        q.system_retries += 1
        if q.system_retries >= SYSTEM_RETRY_CAP:
            await _to_human(db, q, HumanReason.system_retries_used)
            return
        q.status = QuestionStatus.queued
        await db.flush()
        await notify(db, q)
        await route_question(db, q.id, skip_agent_id=run.agent_id)  # the same agent again on the loop's next pass
        return
    record_try(q, run.agent_id, ending, run.reason, _entry_detail(run, await db.get(Agent, run.agent_id)))
    q.attempts += 1
    if q.attempts >= MAX_ATTEMPTS:
        await _to_human(db, q, HumanReason.tries_used)
        return
    q.status = QuestionStatus.queued
    await db.flush()
    await notify(db, q)
    await route_question(db, q.id)
