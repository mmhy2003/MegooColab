"""Workflow engine: the per-task state machine (BRD §6.5, WF-1..WF-8).

It starts, pauses and resumes workflows, creates every workflow run (the only way an agent runs on a task),
and reacts when a run ends (`on_run_finished`). Role-specific outcome handling is a registry
(`ROLE_HANDLERS`) that later stages extend; the board rules live in app/workflow/board.py.

Lock order. Every transaction that changes workflow state or ends a workflow run takes its locks in this order:
  1. the `tasks` row, FOR NO KEY UPDATE: only transactions that may UPDATE the task (board moves, the engine's
     entry points, finish_run). It is the mode stop_runs_before_delete takes, so these serialise with a delete.
  2. the `task_workflows` row, FOR UPDATE (`lock_workflow`).
  3. `agent_runs` rows, FOR UPDATE (`_lock_run` in app/agent_runs/service.py).
TaskEvent inserts take FOR KEY SHARE on the task (the FK check), which conflicts with none of these. A
transaction touching several tasks takes them in task id order (stop_runs_before_delete locks all tasks, then
all workflows, then all runs; the runner-loss paths go run by run in task id order, without step 1).
Nothing that calls an AI provider runs under these locks: a queued run's Knowledge Base and Memory sections are
added after the commit, in dispatch_pending (app/agent_runs/late_context.py), which takes the run row alone, for one
UPDATE.
"""

import contextvars
import logging
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runs.models import ACTIVE_STATUSES, AgentRun, RunPolicy, RunStatus
from app.agent_runs.service import cancel_run, dispatch_pending
from app.agents.models import Agent
from app.agents.service import can_use_agent, is_usable_binding, publish_agents_updated
from app.audit import service as audit
from app.auth.models import User, UserStatus
from app.core.db import SessionLocal
from app.core.events import Event, publish
from app.notifications import service as notifications
from app.notifications.models import Kind
from app.projects.access import can_manage_project, project_team_ids
from app.projects.models import BoardColumn, ColumnCategory, Project, PrReview
from app.runner import worktrees
from app.tasks.models import Task, TaskEvent, TaskType
from app.tasks.service import apply_column, end_position, notify_done, record_event
from app.teams.service import user_team_ids
from app.triggers import emit as trigger_emit
from app.workflow.context import FIX_ROLES, MAX_PROMPT_CHARS, build_prompt, resume_text
from app.workflow.models import (
    DocKind,
    DocStatus,
    Driver,
    Enforcement,
    FinishingOption,
    Needs,
    QuestionStatus,
    ReviewScope,
    RunRole,
    Stage,
    StepReview,
    TaskWorkflow,
    WorkflowDocument,
    WorkflowQuestion,
    WorkflowStatus,
)
from app.workflow.rules import can_act

log = logging.getLogger(__name__)

# ---- roles (AGT-14) -------------------------------------------------------------

ROLE_POLICY: dict[RunRole, RunPolicy] = {
    RunRole.brainstorm: RunPolicy.read_only,
    RunRole.plan: RunPolicy.read_only,
    RunRole.implement: RunPolicy.workspace,
    RunRole.step_review: RunPolicy.read_only,
    RunRole.step_fix: RunPolicy.workspace,
    RunRole.final_review: RunPolicy.read_only,
    RunRole.final_fix: RunPolicy.workspace,
    RunRole.finish: RunPolicy.workspace,
    RunRole.pr_fix: RunPolicy.workspace,
    # the reviewer runs the host's CLI (gh, glab, tea), which the read-only policy refuses; R1 still holds it to
    # changing nothing in the repository
    RunRole.pr_review: RunPolicy.workspace,
    RunRole.freestyle: RunPolicy.workspace,  # a direct conversation: it may change the repository, nothing is reviewed
}
READ_ONLY_ROLES = {role for role, policy in ROLE_POLICY.items() if policy == RunPolicy.read_only}
R1_ROLES = READ_ONLY_ROLES | {RunRole.pr_review}  # runs that must leave the repository as they found it
FRESH_ROLES = {RunRole.step_review, RunRole.final_review, RunRole.final_fix, RunRole.finish, RunRole.pr_fix,
               RunRole.pr_review}  # never resumed
# the role a stage runs when there is no earlier run to repeat
STAGE_ROLE: dict[Stage, RunRole] = {
    Stage.brainstorm: RunRole.brainstorm,
    Stage.design: RunRole.brainstorm,
    Stage.plan: RunRole.plan,
    Stage.build: RunRole.implement,
    Stage.review: RunRole.final_review,
    Stage.done: RunRole.finish,
}

WORKFLOW_TYPES = (TaskType.story, TaskType.task, TaskType.bug)  # what a workflow can run on
MAX_FAILURES = 3  # consecutive failed runs before escalating retries_exhausted (AGT-19)
ACTIVE = (WorkflowStatus.running, WorkflowStatus.waiting_human)
CONTINUE_TEXT = "Your previous run ended before it finished. Continue the same work from where you left off."
# the heading a resume text gets when there is no session to resume and it joins the full prompt instead
RESUME_HEADING = {
    "answer": "Answer", "rejection": "Rejection", "nudge": "Reminder", "findings": "Findings to address",
    "project_answers": "Answers from other projects", "failures_accepted": "Failing tests accepted",
}
NUDGE_TEXT = {
    RunRole.plan: (
        "Your last run ended without asking a question or submitting your plan. Continue: ask the human "
        "with ask_human, or submit your plan with submit_plan."
    ),
}


def session_key(role: RunRole, step: int | None) -> str | None:
    """The `wf.sessions` key a role resumes and stores; None for roles that always start fresh."""
    role = RunRole(role)
    if role in FRESH_ROLES:
        return None
    if role in (RunRole.implement, RunRole.step_fix):
        return f"implement:{step}"
    return role.value


def _now() -> datetime:
    return datetime.now(UTC)


# ---- locks and small helpers ------------------------------------------------------


async def lock_task_row(db: AsyncSession, task_id: uuid.UUID) -> bool:
    """Lock 1 (FOR NO KEY UPDATE). False if the task is gone."""
    found = await db.scalar(select(Task.id).where(Task.id == task_id).with_for_update(key_share=True))
    return found is not None


async def lock_workflow(db: AsyncSession, task_id: uuid.UUID) -> TaskWorkflow | None:
    """Lock 2. Re-locking in the same transaction is a no-op (pending changes are flushed first)."""
    return (
        await db.execute(
            select(TaskWorkflow)
            .where(TaskWorkflow.task_id == task_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def lock_task(db: AsyncSession, task: Task, *, create: bool = False) -> TaskWorkflow | None:
    """Locks 1 and 2 for an engine entry point; 404 if the task was deleted meanwhile."""
    if not await lock_task_row(db, task.id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "task_not_found")
    if create:
        await db.execute(
            insert(TaskWorkflow)
            .values(
                task_id=task.id, driver=Driver.runner, stage=Stage.brainstorm, status=WorkflowStatus.idle,
                enforcement=Enforcement.enforced, review_round=0, failures=0, nudged=False, sessions={},
            )
            .on_conflict_do_nothing(index_elements=["task_id"])
        )
    return await lock_workflow(db, task.id)


async def record_workflow_event(
    db: AsyncSession, task: Task, actor_id: uuid.UUID | None, kind: str, data: dict | None = None
) -> TaskEvent:
    event = await record_event(db, task, actor_id, kind, data or {})
    await publish(db, Event(type="task.updated", project_id=task.project_id, task_id=task.id))
    if task.chat_id is not None:
        from app.chats.service import (
            touch,  # local: the chats modules import the engine
        )

        await touch(db, task.chat_id)
    return event


async def manages(db: AsyncSession, user: User, project: Project) -> bool:
    return can_manage_project(user, await project_team_ids(db, project.id), await user_team_ids(db, user.id))


async def require_actor(db: AsyncSession, user: User, task: Task, wf: TaskWorkflow | None = None) -> None:
    """WF-6: see can_act; else 403."""
    agent_id = task.assignee_agent_id or (wf.agent_id if wf else None)
    agent = await db.get(Agent, agent_id) if agent_id else None
    owner_id = agent.owner_id if agent is not None else None
    if can_act(user, task, wf, False, owner_id):
        return
    if not await manages(db, user, await db.get(Project, task.project_id)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_act_on_workflow")


async def _usable_agent(db: AsyncSession, user: User, task: Task) -> Agent:
    """Start and resume (AGT-5): the task's agent, usable by this user and bound to the project."""
    if task.assignee_agent_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "task_not_assigned_to_agent")
    agent = await db.get(Agent, task.assignee_agent_id)
    project = await db.get(Project, task.project_id)
    if agent is None or not await can_use_agent(db, user, agent, project):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")
    if not await is_usable_binding(db, agent.id, project.id):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "agent_not_bound")
    return agent


async def _require_can_use(db: AsyncSession, user: User, task: Task, wf: TaskWorkflow) -> None:
    """Pause (AGT-5): may this user use the workflow's agent? With the agent gone, managers and admins may."""
    agent_id = task.assignee_agent_id or wf.agent_id
    agent = await db.get(Agent, agent_id) if agent_id else None
    project = await db.get(Project, task.project_id)
    allowed = await can_use_agent(db, user, agent, project) if agent else await manages(db, user, project)
    if not allowed:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")


async def latest_run(db: AsyncSession, task_id: uuid.UUID) -> AgentRun | None:
    """The task's newest workflow run. Runs are created under the workflow lock with an explicit created_at,
    so this order is the creation order."""
    return (
        await db.execute(
            select(AgentRun)
            .where(AgentRun.task_id == task_id, AgentRun.workflow_role.is_not(None))
            .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()


async def active_run(db: AsyncSession, task_id: uuid.UUID) -> AgentRun | None:
    return (
        await db.execute(
            select(AgentRun).where(AgentRun.task_id == task_id, AgentRun.status.in_(ACTIVE_STATUSES)).limit(1)
        )
    ).scalar_one_or_none()


# ---- dispatch after commit ----------------------------------------------------------

_DISPATCH_KEY = "workflow_dispatch_owners"


async def dispatch_queued(db: AsyncSession) -> None:
    """Commit, then hand the runs this session queued to their owners' runners (each dispatch in a session of
    its own, as dispatch_pending commits). Call it at the end of a request that may have enqueued.

    `enqueue` never dispatches itself: it may run inside on_run_finished, within a run's ending transaction,
    whose own caller dispatches once it has committed."""
    owners = db.info.pop(_DISPATCH_KEY, set())
    if not owners:
        return
    await db.commit()
    for owner_id in sorted(owners):
        async with SessionLocal() as s:
            await dispatch_pending(s, owner_id)
            await s.commit()


# ---- state changes --------------------------------------------------------------------


async def set_stage(db: AsyncSession, wf: TaskWorkflow, task: Task, to: Stage) -> None:
    """Only the engine changes the stage (WF-3). Resets the nudge; the plan stage starts a fresh session."""
    to = Stage(to)
    if wf.stage == to:
        return
    frm = wf.stage
    from app.workflow import questions  # local: questions imports this module

    await questions.retire_answers(db, wf.task_id)  # a pending answer belongs to the stage it was asked in
    wf.stage = to
    wf.nudged = False
    if to == Stage.plan:
        wf.sessions.pop(session_key(RunRole.plan, None), None)
    await record_workflow_event(db, task, None, "workflow.stage", {"from": str(frm), "to": str(to)})


def set_step(wf: TaskWorkflow, n: int | None) -> None:
    """Advance the build step; the nudge is per step."""
    if wf.current_step != n:
        wf.current_step = n
        wf.nudged = False


NEEDS_TITLES = {
    Needs.question: "{key}: the agent has a question for you",
    Needs.project_answer: "{key}: waiting for another project's answer",
    Needs.design_approval: "{key}: the design awaits your approval",
    Needs.plan_approval: "{key}: the plan awaits your approval",
    Needs.escalation: "{key} needs a decision: {reason}",
    Needs.human_code_review: "{key}: the pull request awaits your review",
    Needs.merge_confirmation: "{key}: confirming the merge",
}


async def wait_for(
    db: AsyncSession, wf: TaskWorkflow, needs: Needs, *, actor_id: uuid.UUID | None = None, notify: bool = True
) -> None:
    """The workflow waits on a person: the agent's owner and the task's human assignee are told (NOT-1), unless
    `notify` is off (the wait is only a resting state: an agent's review of the pull request handles it)."""
    wf.status = WorkflowStatus.waiting_human
    wf.needs = Needs(needs)
    wf.waiting_since = datetime.now(UTC)
    if not notify:
        return
    task = await db.get(Task, wf.task_id)
    project = await db.get(Project, task.project_id)
    agent_id = wf.agent_id or task.assignee_agent_id
    owner = await db.scalar(select(Agent.owner_id).where(Agent.id == agent_id)) if agent_id else None
    key = f"{project.key}-{task.number}"
    recipients, link = [owner, task.assignee_user_id], f"/projects/{project.key}/board?task={key}"
    if task.in_chat:  # a chat round: the person who started the chat follows it, in the chat
        from app.chats.service import (
            chat_people,  # local: the chats modules import the engine
        )

        recipients, link = await chat_people(db, task)
    await notifications.notify(
        db, recipients, Kind.needs_you,
        title=NEEDS_TITLES[wf.needs].format(key=key, reason=wf.escalation_reason or "escalated"), body=task.title,
        link=link, task_id=task.id, project_id=project.id, actor_id=actor_id,
    )


async def escalate(db: AsyncSession, wf: TaskWorkflow, reason: str, *, cause: str | None = None) -> None:
    """A person decides. `reason` is the lookup key for the handlers and texts; `cause`, when set, is recorded with
    it in the event (what went wrong, say the error code of a failed read)."""
    task = await db.get(Task, wf.task_id)
    wf.escalation_reason = reason
    await wait_for(db, wf, Needs.escalation)
    data = {"reason": reason} | ({"cause": cause} if cause is not None else {})
    await record_workflow_event(db, task, None, "workflow.escalated", data)
    await trigger_emit.task_needs_person(db, task, reason)


async def _latest_findings(db: AsyncSession, task_id: uuid.UUID, role: RunRole, step: int | None) -> list[dict]:
    scope = ReviewScope.step if role == RunRole.step_fix else ReviewScope.final
    stmt = select(StepReview.findings).where(StepReview.task_id == task_id, StepReview.scope == scope)
    if scope == ReviewScope.step:
        stmt = stmt.where(StepReview.step == step)
    found = await db.scalar(stmt.order_by(StepReview.round.desc(), StepReview.created_at.desc()).limit(1))
    return list(found or [])


async def _previous_findings(db: AsyncSession, wf: TaskWorkflow, role: RunRole, step: int | None) -> list[dict] | None:
    """A re-review (round > 1 of a step review, round 2 of the final review) sees the round before's findings."""
    if wf.review_round <= 1 or role not in (RunRole.step_review, RunRole.final_review):
        return None
    scope = ReviewScope.step if role == RunRole.step_review else ReviewScope.final
    stmt = select(StepReview.findings).where(
        StepReview.task_id == wf.task_id, StepReview.scope == scope, StepReview.round < wf.review_round
    )
    if scope == ReviewScope.step:
        stmt = stmt.where(StepReview.step == step)
    found = await db.scalar(stmt.order_by(StepReview.round.desc(), StepReview.created_at.desc()).limit(1))
    return list(found) if found else None


async def _implementer_reports(
    db: AsyncSession, task_id: uuid.UUID, role: RunRole, step: int | None
) -> list[dict] | None:
    """What the implementer reported with complete_step (summary, tests_passed, test_command), the newest report
    per step: for the step a step review checks, or every step for the final review. Reviewers judge this
    evidence instead of re-running the tests (they are read-only)."""
    if role not in (RunRole.step_review, RunRole.final_review):
        return None
    stmt = select(AgentRun.step, AgentRun.step_result).where(
        AgentRun.task_id == task_id,
        AgentRun.workflow_role.in_((RunRole.implement, RunRole.step_fix)),
        AgentRun.step_result.has_key("tests_passed"),
    )
    if role == RunRole.step_review:
        stmt = stmt.where(AgentRun.step == step)
    latest: dict[int, dict] = {}
    for n, result in (await db.execute(stmt.order_by(AgentRun.created_at, AgentRun.id))).all():
        latest[n] = result
    return [{"step": n, **latest[n]} for n in sorted(latest)]


# When the Done stage begins, finish.enter_done freezes the effective option into wf.finishing_override and records
# wf.finish_requires_human_review, so later project changes do not affect the run.
def requires_human_review(project: Project, wf: TaskWorkflow) -> bool:
    """The task waits on its pull request (a person's or an agent's review). The frozen requirement; a Done-stage row
    from before it existed falls back to the live setting."""
    if wf.stage == Stage.done and wf.finish_requires_human_review is not None:
        return wf.finish_requires_human_review
    return pr_review_mode(project, wf) != PrReview.none


def tolerates_known(project: Project, wf: TaskWorkflow) -> bool:
    """MC-97: whether a finish goes on when its only failing tests are known ones (failing on the start commit, or
    flaky). Frozen when the Done stage began; a row from before falls back to the project's setting."""
    if wf.stage == Stage.done and wf.finish_tolerates_known is not None:
        return wf.finish_tolerates_known
    return project.tolerate_known_test_failures


def pr_review_mode(project: Project, wf: TaskWorkflow) -> PrReview:
    """Who reviews the pull request: frozen when the Done stage began, else the project's setting. A row frozen
    before piece 4 has only the yes/no: yes was a person."""
    if wf.stage == Stage.done and wf.finish_requires_human_review is not None:
        if wf.finish_pr_review:
            return PrReview(wf.finish_pr_review)
        return PrReview.human if wf.finish_requires_human_review else PrReview.none
    return PrReview(project.pr_review)


UNKNOWN_START = "unknown — deliver into the branch the task branch was created from (git merge-base helps)"


def delivery_lines(task: Task) -> str:
    """Where the finish run delivers (Branch from): the recorded start branch and, for a production fix, the
    default branch it is also brought back into. Stated outside untrusted blocks: task text never decides this."""
    lines = f"Start branch: {task.start_branch or UNKNOWN_START}"
    if task.back_merge_into:
        lines += f"\nBack-merge into: {task.back_merge_into}"
    return lines


def finishing_option(project: Project, wf: TaskWorkflow) -> FinishingOption:
    """WF-6a/6b: human code review forces a pull request; else the task's override; else the project's option."""
    if wf.stage == Stage.done and wf.finish_requires_human_review is not None:  # frozen when Done began
        return FinishingOption(wf.finishing_override)
    if PrReview(project.pr_review) != PrReview.none:
        return FinishingOption.pull_request
    return FinishingOption(wf.finishing_override or project.finishing_option)


async def enqueue(
    db: AsyncSession,
    wf: TaskWorkflow,
    task: Task,
    role: RunRole | str,
    *,
    step: int | None = None,
    resume_kind: str | None = None,
    payload=None,
    requested_by: uuid.UUID,
    resume_prompt: str | None = None,
    resume_session_ref: str | None = None,
    agent_id: uuid.UUID | None = None,
) -> AgentRun:
    """Queue the next workflow run. The caller holds the workflow lock; dispatch happens after commit
    (`dispatch_queued`, or the run-ending path's own dispatch).

    Resuming roles continue their stored session (`wf.sessions`) with `resume_text(resume_kind, payload)`, or
    an explicit `resume_prompt`; without a stored session the run starts fresh from its full prompt. Fix roles
    get the latest review's findings in their prompt."""
    role = RunRole(role)
    if wf.driver != Driver.runner:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_not_runner_driven")
    if task.assignee_agent_id is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "task_not_assigned_to_agent")
    if await active_run(db, task.id) is not None:  # one active run per task: they would share its worktree
        raise HTTPException(status.HTTP_409_CONFLICT, "task_has_active_run")
    # a reviewer may be another agent than the task's (piece 4): it runs, the workflow's agent stays the task's
    agent = await db.get(Agent, agent_id or task.assignee_agent_id)
    findings = await _latest_findings(db, task.id, role, step) if role in FIX_ROLES else None
    key_override = "design_revision" if role == RunRole.brainstorm and wf.stage == Stage.design else None
    extra = None
    fix_n = finish.fix_round(wf)  # a fix round on the tests that failed at finish (MC-98)
    if fix_n is not None and role == RunRole.final_fix:
        key_override, findings = "finish_fix", None
        extra = [await finish.fix_section(db, wf, task)]
    round_review = fix_n is not None and role == RunRole.final_review  # only the fix: no earlier findings, reports
    if round_review:
        key_override = "finish_fix_review"
        extra = [finish.fix_review_section(wf)]
    if role == RunRole.finish:
        project = await db.get(Project, task.project_id)
        option = finishing_option(project, wf)
        known = "tolerated" if tolerates_known(project, wf) else "not tolerated"
        extra = [
            f"## Finishing\nFinishing option: {option.value}\n{delivery_lines(task)}\nKnown failing tests: {known}"
        ]
    if role == RunRole.pr_fix:
        from app.git import send_back  # local: the git modules import this one

        extra = [send_back.prompt_section(wf, task)]
    if role == RunRole.pr_review:
        from app.git import agent_review  # local: the git modules import this one

        extra = [await agent_review.prompt_section(db, wf)]
    from app.workflow import (
        records as run_records,  # local: records imports this module
    )

    if not round_review:  # a fix round at finish (MC-98) is not compared
        extra = [*(extra or []), *await run_records.baseline_sections(db, wf, role, step)]
    prompt, meth = await build_prompt(
        db, task, role, step=step, findings=findings, key_override=key_override,
        previous_findings=None if round_review else await _previous_findings(db, wf, role, step),
        extra_sections=extra,
        reports=None if round_review else await _implementer_reports(db, task.id, role, step),
        records=await run_records.review_records(db, task.id, role, step),
    )
    context_at = len(prompt)  # the late sections go here, before any resume note (late_context)
    key = session_key(role, step)
    # a fresh-by-design role has no stored session; an answer resumes the asking run's own (resume_session_ref)
    session = resume_session_ref or (wf.sessions.get(key) if key else None)
    text = resume_text(resume_kind, payload) if resume_kind else resume_prompt
    if session:  # a resumed session sees only this text: what it must still be told rides along
        from app.workflow.context import resume_extra

        tail = await resume_extra(db, task, role)
        if tail:
            text = f"{text}\n\n{tail}" if text else tail
    if text and not session and text != CONTINUE_TEXT:
        # nothing to resume: the answer, rejection, reminder or findings go at the end of the full prompt, under a
        # heading and within its size limit (a bare "continue" means nothing to a fresh session)
        note = f"\n\n## {RESUME_HEADING.get(resume_kind, 'Message')}\n" + text
        prompt += note[: max(0, MAX_PROMPT_CHARS - len(prompt))]
    run = AgentRun(
        task_id=task.id,
        agent_id=agent.id,
        requested_by=requested_by,
        policy=ROLE_POLICY[role],
        prompt=prompt,
        status=RunStatus.queued,
        workflow_role=role,
        stage=wf.stage,
        step=step,
        resume_session_ref=session,
        resume_prompt=text if session else None,
        methodology_version_id=meth.id,
        context_at=context_at,
        created_at=_now(),  # not the transaction's start time: latest_run relies on creation order
    )
    db.add(run)
    await db.flush()
    wf.status = WorkflowStatus.running
    wf.needs = None
    if agent_id is None:
        wf.agent_id = agent.id
    await record_event(db, task, None, "agent_run_queued", {
        "run_id": str(run.id), "agent_id": str(agent.id), "policy": run.policy, "role": role.value, "step": step,
    })
    await publish(db, Event(type="task.updated", project_id=task.project_id, task_id=task.id))
    await publish_agents_updated(db, agent.owner_id, {task.project_id})
    db.info.setdefault(_DISPATCH_KEY, set()).add(agent.owner_id)
    return run


async def hand_to_agent(
    db: AsyncSession, wf: TaskWorkflow, task: Task, role: RunRole | str, *, step: int | None = None, **enqueue_args
) -> AgentRun | None:
    """Give the work back to the agent after a human decision (an answer, an approval, a rejection). A
    runner-driven workflow queues the role's run (`enqueue`). A connect_only one has no run to queue (its agent
    works through its owner's personal MCP token, AGT-32): it simply runs again, and the agent learns what to
    do next from get_workflow."""
    if wf.driver == Driver.connect_only:
        wf.status = WorkflowStatus.running
        wf.needs = None
        return None
    return await enqueue(db, wf, task, role, step=step, **enqueue_args)


async def rerun(
    db: AsyncSession,
    wf: TaskWorkflow,
    task: Task,
    *,
    requested_by: uuid.UUID,
    last: AgentRun | None = None,
    resume_kind: str | None = None,
    payload=None,
) -> AgentRun:
    """Run the current role and step again: a retry, a nudge, a resume after a pause or an escalation retry.
    A message the last run may never have processed (it did not complete) is carried over."""
    last = last or await latest_run(db, task.id)
    if last is not None:
        role, step = RunRole(last.workflow_role), last.step
    else:
        role = STAGE_ROLE[wf.stage]
        step = wf.current_step if role == RunRole.implement else None
    text = None
    if resume_kind is None:
        carried = last.resume_prompt if last is not None and last.status != RunStatus.completed else None
        text = carried or CONTINUE_TEXT
    # a review run (piece 4) runs again on the project's reviewer, when that is another agent than the task's
    other = None
    if role == RunRole.pr_review:
        reviewer = (await db.get(Project, task.project_id)).pr_reviewer_agent_id
        other = reviewer if reviewer not in (None, task.assignee_agent_id) else None
    return await enqueue(
        db, wf, task, role, step=step, resume_kind=resume_kind, payload=payload, requested_by=requested_by,
        resume_prompt=text, agent_id=other,
    )


async def owner_id(db: AsyncSession, run: AgentRun) -> uuid.UUID:
    return await db.scalar(select(Agent.owner_id).where(Agent.id == run.agent_id))


async def _owner_deactivated(db: AsyncSession, run: AgentRun) -> bool:
    owner_status = await db.scalar(
        select(User.status).join(Agent, Agent.owner_id == User.id).where(Agent.id == run.agent_id)
    )
    return owner_status == UserStatus.deactivated


# ---- start / pause / resume (AGT-5: can_use_agent) -----------------------------------


async def _begin(
    db: AsyncSession, user: User, task: Task, *, stage: Stage, enforcement: Enforcement
) -> TaskWorkflow:
    """What starting a workflow and a freestyle round share: the checks, a clean workflow at `stage`, the started
    event. The caller queues the first run."""
    if task.type not in WORKFLOW_TYPES:  # plan subtasks cannot hang under an epic or a subtask
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "workflow_not_supported_for_type")
    agent = await _usable_agent(db, user, task)
    wf = await lock_task(db, task, create=True)
    # again under the task lock: a concurrent PATCH may have made it an epic since `task` was loaded
    if await db.scalar(select(Task.type).where(Task.id == task.id)) not in WORKFLOW_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "workflow_not_supported_for_type")
    if wf.status in (*ACTIVE, WorkflowStatus.paused):
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_active")
    if wf.status == WorkflowStatus.finished:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_finished")
    wf.driver = Driver.runner
    wf.stage = stage
    wf.needs = None
    wf.enforcement = enforcement
    wf.agent_id = agent.id
    wf.current_step = None
    wf.review_round = 0
    wf.failures = 0
    wf.nudged = False
    wf.escalation_reason = None
    wf.sessions.clear()
    wf.started_at = _now()
    wf.finished_at = None
    await record_workflow_event(db, task, user.id, "workflow.started", {"agent_id": str(agent.id)})
    return wf


async def start(db: AsyncSession, user: User, task: Task) -> TaskWorkflow:
    """Start the agent-driven workflow at brainstorm with a fresh brainstorm run."""
    wf = await _begin(db, user, task, stage=Stage.brainstorm, enforcement=Enforcement.enforced)
    await enqueue(db, wf, task, RunRole.brainstorm, requested_by=user.id)
    return wf


async def start_freestyle(db: AsyncSession, user: User, task: Task) -> TaskWorkflow:
    """Start a freestyle round (app.workflow.freestyle): no stages and no reviews (nothing is enforced: the agent
    does what the person asks), the first turn queued."""
    wf = await _begin(db, user, task, stage=Stage.build, enforcement=Enforcement.unenforced)
    await freestyle.queue_turn(db, wf, task, requested_by=user.id)
    return wf


async def pause(db: AsyncSession, user: User, task: Task) -> TaskWorkflow:
    """Pause an active workflow and cancel its run (as this user: cancelled_by). It is never retried.

    A connect_only workflow (AGT-32) has no run: its assignee, a project manager or an admin may pause it, so an
    abandoned one stops holding its card and assignee. Its assignee's next stage tool resumes it."""
    wf = await lock_task(db, task)
    if wf is None or wf.driver == Driver.manual or wf.status not in ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_not_active")
    if wf.driver == Driver.connect_only:
        await require_actor(db, user, task, wf)
        wf.status = WorkflowStatus.paused
        wf.needs = None
        await record_workflow_event(db, task, user.id, "workflow.paused", {"reason": "manual"})
        return wf
    await _require_can_use(db, user, task, wf)
    wf.status = WorkflowStatus.paused
    wf.needs = None  # an escalation keeps its reason, so resuming returns to it
    await record_workflow_event(db, task, user.id, "workflow.paused")
    run = await active_run(db, task.id)
    if run is not None:
        await cancel_run(db, user, run)
    return wf


async def _pending_need(db: AsyncSession, wf: TaskWorkflow) -> Needs | None:
    """What a resumed workflow is waiting for, if a human still owes an answer or a decision."""
    if wf.escalation_reason:
        return Needs.escalation
    open_q = await db.scalar(
        select(WorkflowQuestion.id)
        .where(WorkflowQuestion.task_id == wf.task_id, WorkflowQuestion.status == QuestionStatus.open)
        .limit(1)
    )
    if open_q is not None:
        return Needs.question
    from app.a2a import waits  # local: the a2a modules import the engine

    if wf.driver == Driver.runner and await waits.open_waits(db, wf.task_id):
        return Needs.project_answer  # a connect-only agent asks through its own token: nothing here resumes it
    # a design submitted by a run that ended while the workflow was paused left the stage at brainstorm
    kind = {Stage.brainstorm: DocKind.design, Stage.design: DocKind.design, Stage.plan: DocKind.plan}.get(wf.stage)
    if kind is not None:
        submitted = await db.scalar(
            select(WorkflowDocument.id)
            .where(
                WorkflowDocument.task_id == wf.task_id,
                WorkflowDocument.kind == kind,
                WorkflowDocument.status == DocStatus.submitted,
            )
            .limit(1)
        )
        if submitted is not None:
            return Needs.design_approval if kind == DocKind.design else Needs.plan_approval
    if wf.stage == Stage.done and wf.finish_outcome and wf.status != WorkflowStatus.finished:
        # the finish run reported with passing tests, or its failing tests were settled (known or accepted, which
        # counts like passing tests): the PR waits for its approval
        task = await db.get(Task, wf.task_id)
        reported = await db.scalar(
            select(AgentRun.step_result)
            .where(
                AgentRun.task_id == wf.task_id,
                AgentRun.workflow_role == RunRole.finish,
                AgentRun.step_result.has_key("tests_passed"),
            )
            .order_by(AgentRun.created_at.desc(), AgentRun.id.desc())
            .limit(1)
        )
        project = await db.get(Project, task.project_id)
        if ((reported or {}).get("tests_passed") is True or (wf.finish_tests or {}).get("settled")) and (
            requires_human_review(project, wf)
        ):
            last = await latest_run(db, wf.task_id)
            reviewed = (
                pr_review_mode(project, wf) == PrReview.agent and last is not None
                and last.workflow_role == RunRole.pr_review
            )
            if reviewed and not (last.step_result or {}).get("verdict"):
                return None  # the agent's review never finished: it runs again
            if reviewed and (last.step_result or {}).get("merged") is True:
                from app.git import (
                    agent_review,  # local: the git modules import this one
                )

                return await agent_review.merge_wait(db, wf, task)  # the agent merged: confirming it, as before
            return Needs.human_code_review
    return None


async def resume(db: AsyncSession, user: User, task: Task) -> TaskWorkflow:
    """Resume a paused workflow: back to the wait it was in, or the current role and step run again."""
    agent = await _usable_agent(db, user, task)
    wf = await lock_task(db, task)
    if wf is None or wf.driver != Driver.runner or wf.status != WorkflowStatus.paused:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_not_paused")
    wf.agent_id = agent.id
    wf.failures = 0
    await record_workflow_event(db, task, user.id, "workflow.resumed")
    need = await _pending_need(db, wf)
    if need == Needs.design_approval:
        await set_stage(db, wf, task, Stage.design)  # what the brainstorm handler would have done
    if need == Needs.merge_confirmation:  # nobody is asked; the merge is looked for again at once
        from app.git import agent_review
        from app.git import service as git  # local: the git modules import this one

        await agent_review.rest_after_merge(db, wf, task)
        await git.settle_done(db, wf, task, await git.pull_requests_of_task(db, task.id))  # seen while paused
    elif need == Needs.escalation and wf.escalation_reason == "merge_not_confirmed":
        from app.git import service as git  # local: the git modules import this one

        # the merge it couldn't confirm may have been seen while paused (nothing settled it then): finished
        # without asking anyone; else (a close escalates pr_closed itself) the decision is asked for again
        wf.status, wf.needs = WorkflowStatus.waiting_human, Needs.escalation
        if not await git.settle_done(db, wf, task, await git.pull_requests_of_task(db, task.id)):
            await wait_for(db, wf, need, actor_id=user.id)
    elif need == Needs.project_answer:  # asks nobody: the answer arrives by itself
        await wait_for(db, wf, need, notify=False)
    elif need is not None:
        await wait_for(db, wf, need, actor_id=user.id)
    else:
        from app.workflow import questions  # local: questions imports this module

        # answered while paused: only for the latest run, and only if it is still the current stage (and, in
        # Build, the current step)
        last = await latest_run(db, task.id)
        current = (
            last is not None and last.stage == wf.stage
            and (wf.stage != Stage.build or last.step == wf.current_step)
        )
        pending = await questions.undelivered_answer(db, task.id, last.id) if current else None
        if pending is not None:
            await questions.deliver(db, wf, task, pending, requested_by=user.id)
        else:
            await rerun(db, wf, task, requested_by=user.id)
    return wf


# ---- escalations ----------------------------------------------------------------------

AcceptHandler = Callable[[AsyncSession, TaskWorkflow, Task, User], Awaitable[None]]
# reason -> what `accept` does. Registered by the stages that offer it (build, finish, git); any other reason gets
# 422 cannot_accept_here.
ACCEPT_HANDLERS: dict[str, AcceptHandler] = {}
# reason -> what `retry` does, where repeating the latest run is not it (piece 4: an unavailable reviewer's review
# starts again, rather than the Finish or fix run before it)
RETRY_HANDLERS: dict[str, AcceptHandler] = {}
# reason -> what `fix` does (MC-98: a fix round on the tests that failed at finish); any other reason gets
# 422 cannot_fix_here
FIX_HANDLERS: dict[str, AcceptHandler] = {}


async def _accept_violation(db: AsyncSession, wf: TaskWorkflow, task: Task, user: User) -> None:
    """The human accepts the repository change: the run's output counts, the task stays partially_enforced."""
    run = await latest_run(db, task.id)
    handler = ROLE_HANDLERS.get(RunRole(run.workflow_role)) if run is not None else None
    if handler is not None:
        await handler(db, wf, task, run)


ACCEPT_HANDLERS["enforcement_violation"] = _accept_violation


async def decide_escalation(db: AsyncSession, user: User, task: Task, action: str) -> TaskWorkflow:
    wf = await lock_task(db, task)
    await require_actor(db, user, task, wf)
    if wf is None or wf.status != WorkflowStatus.waiting_human or wf.needs != Needs.escalation:
        raise HTTPException(status.HTTP_409_CONFLICT, "already_decided")
    reason = wf.escalation_reason
    if action == "accept" and reason not in ACCEPT_HANDLERS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cannot_accept_here")
    if action == "fix" and reason not in FIX_HANDLERS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cannot_fix_here")
    await record_workflow_event(db, task, user.id, "escalation.decided", {"action": action, "reason": reason})
    await audit.record(
        db, f"workflow.{action}", actor_id=user.id, target_type="task", target_id=task.id, data={"reason": reason}
    )
    wf.escalation_reason = None
    wf.needs = None
    if action == "pause":
        wf.status = WorkflowStatus.paused
        await record_workflow_event(db, task, user.id, "workflow.paused")
    elif action == "retry":
        wf.failures = 0
        wf.nudged = False
        wf.status = WorkflowStatus.running
        if await _retry_commit_first(db, wf, task, user, reason):
            pass
        elif reason in RETRY_HANDLERS:
            await RETRY_HANDLERS[reason](db, wf, task, user)
        else:
            await rerun(db, wf, task, requested_by=user.id)
    elif action == "fix":
        wf.failures = 0
        wf.nudged = False
        wf.status = WorkflowStatus.running
        await FIX_HANDLERS[reason](db, wf, task, user)
    else:  # accept
        wf.status = WorkflowStatus.running
        await ACCEPT_HANDLERS[reason](db, wf, task, user)
    return wf


# ---- manual driver (WF-11) -------------------------------------------------------------


async def set_manual(db: AsyncSession, user: User, task: Task, stage: Stage) -> TaskWorkflow:
    """A human's opt-in checklist: records the stage, without enforcement, approvals or runs."""
    if task.assignee_agent_id is not None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "task_assigned_to_agent")
    if task.assignee_user_id != user.id and not await manages(db, user, await db.get(Project, task.project_id)):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_act_on_workflow")
    wf = await lock_task(db, task, create=True)
    if wf.status in ACTIVE:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_active")
    if wf.driver != Driver.manual:
        wf.driver = Driver.manual
        wf.enforcement = Enforcement.unenforced
        wf.needs = None
        wf.escalation_reason = None
        wf.failures = 0
        wf.nudged = False
        wf.review_round = 0
        wf.sessions.clear()
        wf.started_at = _now()
    frm = wf.stage
    wf.stage = Stage(stage)
    wf.status = WorkflowStatus.finished if wf.stage == Stage.done else WorkflowStatus.idle
    wf.finished_at = _now() if wf.stage == Stage.done else None
    if frm != wf.stage:
        await record_workflow_event(db, task, user.id, "workflow.stage", {"from": str(frm), "to": str(wf.stage)})
    return wf


# ---- connect-only driver (AGT-32) --------------------------------------------------------------
# An agent working through its owner's personal MCP token on the owner's own task. The documents, questions and
# approvals are the same as for a runner-driven workflow, but nothing is ever queued (`hand_to_agent`), and
# nothing is enforced. Its stages are gated by documents.submit_connect_only and build.complete_step_connect_only,
# called from the MCP tools (app/mcp_server/workflow_tools.py).


def check_connect_only(user: User, task: Task, wf: TaskWorkflow | None) -> None:
    """A personal token drives only its owner's own task (403 not_your_task), never one MegooColab drives
    (409 runner_driven): a human's own MCP client cannot submit for their agent."""
    if task.assignee_agent_id is not None or (
        wf is not None and wf.driver == Driver.runner and wf.status != WorkflowStatus.idle
    ):
        raise HTTPException(status.HTTP_409_CONFLICT, "runner_driven")
    if task.assignee_user_id != user.id:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "not_your_task")


async def lock_connect_only(db: AsyncSession, user: User, task: Task) -> TaskWorkflow:
    """Locks 1 and 2 for a connect-only stage tool. The first one starts the workflow: driver connect_only,
    enforcement unenforced, stage brainstorm, running (a manual checklist is replaced)."""
    wf = await lock_task(db, task)
    # again under the task lock: the assignee or type may have changed since `task` was loaded
    await db.refresh(task, ["assignee_user_id", "assignee_agent_id", "type"])
    check_connect_only(user, task, wf)
    if wf is not None and wf.driver == Driver.connect_only:
        if wf.status == WorkflowStatus.paused:
            await _resume_connect_only(db, user, wf, task)
        return wf
    if task.type not in WORKFLOW_TYPES:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "workflow_not_supported_for_type")
    if wf is None:
        wf = await lock_task(db, task, create=True)
    wf.driver = Driver.connect_only
    wf.enforcement = Enforcement.unenforced
    wf.stage = Stage.brainstorm
    wf.status = WorkflowStatus.running
    wf.needs = None
    wf.agent_id = None
    wf.current_step = None
    wf.review_round = 0
    wf.failures = 0
    wf.nudged = False
    wf.escalation_reason = None
    wf.sessions.clear()
    wf.started_at = _now()
    wf.finished_at = None
    await record_workflow_event(db, task, user.id, "workflow.started", {"driver": Driver.connect_only.value})
    return wf


async def _resume_connect_only(db: AsyncSession, user: User, wf: TaskWorkflow, task: Task) -> None:
    """A stage tool on a paused connect_only workflow: it runs again, or waits again for the answer or the
    approval a human still owes (a decision needs that wait, see documents.decide)."""
    await record_workflow_event(db, task, user.id, "workflow.resumed")
    need = await _pending_need(db, wf)
    if need == Needs.design_approval:
        await set_stage(db, wf, task, Stage.design)
    if need is not None:
        await wait_for(db, wf, need, actor_id=user.id)
    else:
        wf.status = WorkflowStatus.running
        wf.needs = None


def hand_over_to_runner(wf: TaskWorkflow) -> None:
    """A paused connect_only workflow reassigned to an agent: back to an idle runner workflow at brainstorm,
    ready to start. Its documents stay."""
    wf.driver = Driver.runner
    wf.enforcement = Enforcement.enforced
    wf.stage = Stage.brainstorm
    wf.status = WorkflowStatus.idle
    wf.needs = None
    wf.agent_id = None
    wf.current_step = None
    wf.review_round = 0
    wf.failures = 0
    wf.nudged = False
    wf.escalation_reason = None
    wf.sessions.clear()
    wf.finished_at = None


async def require_connect_only_running(db: AsyncSession, wf: TaskWorkflow) -> None:
    """Before a connect-only agent submits a document or completes a step: the workflow is running (not
    finished, not waiting for a human) and no question of the task is still open. An open question is refused
    rather than withdrawn: the human may be answering it."""
    if wf.status == WorkflowStatus.finished:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_finished")
    open_q = await db.scalar(
        select(WorkflowQuestion.id)
        .where(WorkflowQuestion.task_id == wf.task_id, WorkflowQuestion.status == QuestionStatus.open)
        .limit(1)
    )
    if open_q is not None:
        raise HTTPException(status.HTTP_409_CONFLICT, "question_open")  # answer or withdraw it first
    if wf.status != WorkflowStatus.running:
        raise HTTPException(status.HTTP_409_CONFLICT, "workflow_not_running")


# ---- run outcomes ------------------------------------------------------------------------

RoleHandler = Callable[[AsyncSession, TaskWorkflow, Task, AgentRun], Awaitable[None]]
# role -> handling of a completed run. Each handler must leave the workflow either waiting, finished, or with a
# new run queued: that is what makes on_run_finished idempotent (see there).
ROLE_HANDLERS: dict[RunRole, RoleHandler] = {}

_handling: contextvars.ContextVar[bool] = contextvars.ContextVar("workflow_handling", default=False)


def _git_changed(run: AgentRun) -> bool:
    """R1: a read-only run moved HEAD or left edits. Without both reports (an old runner, or a run that never
    reached the runner) nothing is known. Edits that were already there when it started are not its own."""
    before, after = run.git_before, run.git_after
    if not before or not after:
        return False
    return before.get("head") != after.get("head") or (bool(after.get("dirty")) and not before.get("dirty"))


# ---- uncommitted work ---------------------------------------------------------------------------
# A run that may change the repository and ends with its work uncommitted would hand that work to a read-only review,
# which can't commit it and can't approve it either. It goes back to its agent to commit (once); then a human decides.

COMMIT_TEXT = (
    "You left changes in the worktree uncommitted, and nothing can be reviewed until they are committed. Look at "
    "`git status` and `git diff`, then commit the work as one commit with a conventional message. Never commit "
    "`.megoocolab/`; remove stray files you created instead of committing them. Leave the worktree clean, change "
    "nothing else, and end your turn."
)
COMMIT_PUSH_TEXT = COMMIT_TEXT.replace("and end your turn.", "push the commit to the pull request's branch, and end your "
                                       "turn.")
COMMIT_MARK = "You left changes in the worktree uncommitted"
# the review that follows each work role, and the work role whose work a review looks at
REVIEW_OF_WORK = {RunRole.step_review: RunRole.step_fix, RunRole.final_review: RunRole.final_fix,
                  RunRole.pr_review: RunRole.pr_fix}


def left_uncommitted(run: AgentRun) -> bool:
    # not git_after.dirty: that is anything the run changed, a __pycache__ it made or removed included. A runner
    # too old to say leaves the work to the review, as before.
    return (run.git_after or {}).get("uncommitted") is True


def is_commit_run(run: AgentRun) -> bool:
    """The run was sent back only to commit what an earlier run left uncommitted."""
    return COMMIT_MARK in (run.resume_prompt or "") or COMMIT_MARK in (run.prompt or "")


async def _queue_commit(db: AsyncSession, wf: TaskWorkflow, task: Task, role: RunRole, step: int | None, *,
                        session: str | None, requested_by: uuid.UUID) -> AgentRun:
    text = COMMIT_PUSH_TEXT if role == RunRole.pr_fix else COMMIT_TEXT
    wf.nudged = False
    return await enqueue(db, wf, task, role, step=step, resume_kind="nudge", payload=text,
                         resume_session_ref=session if role in FRESH_ROLES else None, requested_by=requested_by)


async def send_back_to_commit(db: AsyncSession, wf: TaskWorkflow, task: Task, run: AgentRun) -> None:
    """`run` ended with its work uncommitted: the same agent, in the same session, commits it. A run that was
    already sent back for that and still left it uncommitted goes to a human (uncommitted_changes)."""
    if is_commit_run(run):
        await escalate(db, wf, "uncommitted_changes")
        return
    role = RunRole(run.workflow_role)
    await record_workflow_event(db, task, None, "workflow.uncommitted", {"role": role.value, "step": run.step})
    await _queue_commit(db, wf, task, role, run.step, session=run.session_ref, requested_by=await owner_id(db, run))


async def _retry_commit_first(db: AsyncSession, wf: TaskWorkflow, task: Task, user: User, reason: str | None) -> bool:
    """Retry where uncommitted work is what's stuck: it goes back to be committed, and is reviewed after. True when
    that is the case: the escalation is uncommitted_changes, or the latest run is a review that started on
    uncommitted work (a task stuck before this check existed)."""
    last = await latest_run(db, task.id)
    if last is None or last.workflow_role is None:
        return False
    role = RunRole(last.workflow_role)
    if reason == "uncommitted_changes":
        work, session = role, last.session_ref
    elif role in REVIEW_OF_WORK and (last.git_before or {}).get("dirty"):
        work, session = REVIEW_OF_WORK[role], None
        await record_workflow_event(db, task, None, "workflow.uncommitted", {"role": work.value, "step": last.step})
    else:
        return False
    await _queue_commit(db, wf, task, work, last.step, session=session, requested_by=user.id)
    return True


async def on_run_finished(db: AsyncSession, run: AgentRun) -> None:
    """React to a workflow run reaching a terminal status. Called by every path that ends a run, after the
    transition, inside its transaction (the caller holds the workflow lock, then the run lock).

    Idempotent: only the task's newest workflow run is handled, and only while the workflow is `running`;
    handling always queues a newer run or leaves `running`, so a second call does nothing. Not re-entrant:
    a run ending inside another run's handling is not handled again."""
    if run.workflow_role is None or run.status in ACTIVE_STATUSES or _handling.get():
        return
    token = _handling.set(True)
    try:
        async with db.begin_nested():  # a failure here must not undo the run's own end
            await _on_run_finished(db, run)
    except Exception:
        log.exception("workflow: handling the end of run %s failed", run.id)
        wf = await lock_workflow(db, run.task_id)
        if wf is not None and wf.status == WorkflowStatus.running:
            if run.workflow_role == RunRole.freestyle:  # a freestyle round never escalates: the next message retries
                await wait_for(db, wf, Needs.reply, notify=False)
            else:
                await escalate(db, wf, "engine_error")  # a human can retry
    finally:
        _handling.reset(token)


async def _on_run_finished(db: AsyncSession, run: AgentRun) -> None:
    wf = await lock_workflow(db, run.task_id)
    if wf is None or wf.driver != Driver.runner:
        return
    newest = await latest_run(db, run.task_id)
    if newest is None or newest.id != run.id:
        return  # a superseded run's late end changes nothing
    role = RunRole(run.workflow_role)
    key = session_key(role, run.step)
    if key and run.session_ref and run.agent_id == wf.agent_id:  # also while paused: resume continues it
        wf.sessions[key] = run.session_ref
    if wf.status != WorkflowStatus.running:
        return  # paused, or already handled
    task = await db.get(Task, run.task_id)
    if run.status == RunStatus.cancelled and run.cancelled_by is not None:
        # a human cancelled the run itself: the workflow pauses with it, and the run is never retried
        wf.status = WorkflowStatus.paused
        await record_workflow_event(db, task, run.cancelled_by, "workflow.paused", {"run_id": str(run.id)})
        return
    if role in R1_ROLES and _git_changed(run):
        # R1, whatever the outcome: an agent that commits and then errors out is caught too, never retried
        wf.enforcement = Enforcement.partially_enforced
        await record_workflow_event(db, task, None, "enforcement.violation", {"stage": str(run.stage), "role": role.value})
        await escalate(db, wf, "enforcement_violation")
        return
    requester_id = await owner_id(db, run)
    if run.status == RunStatus.cancelled and run.reason == "user_deactivated" and await _owner_deactivated(db, run):
        # the agent's owner is gone: nothing could ever run, so the workflow pauses instead of retrying
        wf.status = WorkflowStatus.paused
        await record_workflow_event(db, task, None, "workflow.paused", {"reason": "owner_deactivated"})
        return
    if run.status in (RunStatus.failed, RunStatus.cancelled) and role == RunRole.freestyle:
        await freestyle.wait_after_failure(db, wf, task, run)  # never retried: it waits for the next message
        return
    if run.status in (RunStatus.failed, RunStatus.cancelled):  # a cancel nobody asked for counts as a failure
        wf.failures += 1
        if wf.failures >= MAX_FAILURES:
            await escalate(db, wf, "retries_exhausted")
        else:
            await rerun(db, wf, task, last=run, requested_by=requester_id)
        return
    wf.failures = 0
    from app.a2a import waits  # local: the a2a modules import the engine

    if await waits.hold_after_run(db, wf, task, run):
        return  # it can't go on without another project's answer: it waits for it, quietly
    handler = ROLE_HANDLERS.get(role)
    if handler is not None:
        await handler(db, wf, task, run)


# ---- brainstorm and plan --------------------------------------------------------------------

STAGE_DOC = {RunRole.brainstorm: DocKind.design, RunRole.plan: DocKind.plan}


async def _handle_brainstorm_or_plan(db: AsyncSession, wf: TaskWorkflow, task: Task, run: AgentRun) -> None:
    """WF-5: a question waits for the answer; a submitted design or plan waits for approval; neither gets one
    nudge, then an escalation."""
    asked = await db.scalar(
        select(WorkflowQuestion.id)
        .where(WorkflowQuestion.run_id == run.id, WorkflowQuestion.status == QuestionStatus.open)
        .limit(1)
    )
    if asked is not None:
        await wait_for(db, wf, Needs.question)
        return
    role = RunRole(run.workflow_role)
    kind = STAGE_DOC[role]
    submitted = await db.scalar(
        select(WorkflowDocument.id)
        .where(
            WorkflowDocument.submitted_run_id == run.id,
            WorkflowDocument.kind == kind,
            WorkflowDocument.status == DocStatus.submitted,
        )
        .limit(1)
    )
    if submitted is not None:
        if kind == DocKind.design:
            await set_stage(db, wf, task, Stage.design)
            await wait_for(db, wf, Needs.design_approval)
        else:
            await wait_for(db, wf, Needs.plan_approval)
        return
    from app.workflow import questions  # local: questions imports this module

    pending = await questions.undelivered_answer(db, task.id, run.id)
    if pending is not None:  # answered while this run was still running: it gets the answer, not a nudge
        await questions.deliver(db, wf, task, pending, requested_by=await owner_id(db, run))
        return
    if not wf.nudged:
        wf.nudged = True
        await rerun(
            db, wf, task, last=run, requested_by=await owner_id(db, run),
            resume_kind="nudge", payload=NUDGE_TEXT.get(role),
        )
        return
    await escalate(db, wf, "no_output")


ROLE_HANDLERS[RunRole.brainstorm] = _handle_brainstorm_or_plan
ROLE_HANDLERS[RunRole.plan] = _handle_brainstorm_or_plan


# ---- engine card moves (WF-2) ------------------------------------------------------------------


async def move_to_category(db: AsyncSession, task: Task, category: str) -> None:
    """Move the card to the end of the first column of `category`. Recorded like a human move
    (`status_changed`), with no actor and `by: "workflow"`. A board without such a column (only before and done
    are required) keeps the card where it is: recorded as `workflow.no_column`, and the workflow goes on."""
    column = (
        await db.execute(
            select(BoardColumn)
            .where(BoardColumn.project_id == task.project_id, BoardColumn.category == category)
            .order_by(BoardColumn.position)
            .limit(1)
        )
    ).scalar_one_or_none()
    if column is None:
        await record_workflow_event(db, task, None, "workflow.no_column", {"category": str(category)})
        return
    if task.column_id == column.id:
        return
    frm = task.column_id
    was_done = await db.scalar(select(BoardColumn.category).where(BoardColumn.id == frm)) == ColumnCategory.done
    task.position = await end_position(db, column.id)
    apply_column(task, column)
    task.updated_at = _now()
    await record_workflow_event(db, task, None, "status_changed", {
        "from_column": str(frm), "to_column": str(column.id), "to_category": str(column.category), "by": "workflow",
    })
    await trigger_emit.task_moved(db, task, frm, column, None)
    if column.category == ColumnCategory.done and not was_done:
        await notify_done(db, task)
        await worktrees.released(db, task_ids=[task.id])


# The build and finish stages and freestyle turns register their role and accept handlers on import; importing them
# here means every user of the engine (run ends, escalation decisions) has them. Last, as they import this module.
from app.workflow import build, finish, freestyle  # noqa: F401
