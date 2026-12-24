import logging
import re
import uuid
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

from fastapi import HTTPException, status
from sqlalchemy import and_, func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.a2a.models import Question
from app.agent_runs.models import ACTIVE_STATUSES, AgentRun, RunStatus
from app.agent_runs.schemas import RunAgentOut, RunOut
from app.agent_runs.tokens import issue_run_token
from app.agents.models import Agent, AgentBinding, AgentProgram
from app.agents.stage_models import overriding_roles, run_model
from app.kb_drafts.models import KbDraft
from app.secrets import delivery as secret_delivery
from app.agents.service import (
    can_use_agent,
    owner_can_access,
    publish_agents_updated,
)
from app.audit import service as audit
from app.auth.models import Role, User
from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.events import Event, publish
from app.core.text import strip_nul
from app.images import delivery as image_delivery
from app.notifications import service as notifications
from app.notifications.models import Kind
from app.projects.models import Project, ProjectRepository
from app.runner.protocol import (
    CLOSE_UNAUTHORIZED,
    V2_START_FIELDS,
    McpAccess,
    RunBranch,
    RunBranchRepo,
    RunCancel,
    RunFile,
    RunFinished,
    RunModelChoice,
    RunStart,
    RunTask,
    RunUpdate,
)
from app.runner.registry import (
    BRANCH_CAPABILITY,
    CRONS_CAPABILITY,
    DRAFTS_CAPABILITY,
    IMAGES_CAPABILITY,
    MODEL_CAPABILITY,
    OMP_CAPABILITY,
    STAGE_MODEL_CAPABILITY,
    WORKFLOW_CAPABILITY,
    RunnerClosed,
    RunnerConn,
    registry,
)
from app.tasks.branches import valid_branch_name
from app.tasks.models import Task, task_watchers
from app.tasks.service import record_event
from app.workflow.models import (
    DocKind,
    DocStatus,
    RunRole,
    TaskWorkflow,
    WorkflowDocument,
)

# roles whose runs carry the approved design and plan into the worktree
DOC_ROLES = {
    RunRole.implement, RunRole.step_review, RunRole.step_fix, RunRole.final_review, RunRole.final_fix, RunRole.finish,
    RunRole.pr_fix, RunRole.pr_review,
}
# the runner's stable failure codes, kept as a failed run's reason; any other runner error is agent_error
RUNNER_FAILURE_CODES = frozenset({
    "mcp_http_unsupported", "worktree_failed", "not_bound", "files_failed", "commit_failed", "adapter_start_failed",
    "initialize_failed", "session_failed", "prompt_failed", "invalid_run_files", "busy", "git_state_unreadable",
    "start_branch_missing", "repository_not_matched", "start_branch_fetch_failed", "model_unavailable",
    "effort_unavailable", "shutting_down", "model_error",
})
# why a completed answering run gave no answer: OMP's denied tool command (MC-367); kept as the run's reason
TOOL_DENIED_REASONS = frozenset({"tool_denied:eval", "tool_denied:mcp-megoocolab"})

log = logging.getLogger(__name__)


def _now() -> datetime:
    return datetime.now(UTC)


async def _answering_projects(db: AsyncSession, run: AgentRun) -> set[uuid.UUID]:
    """An answering run shows on the answering project's views (its dashboard's Running now), not only its owner's."""
    target = await db.scalar(select(Question.target_project_id).where(Question.id == run.question_id))
    return {target} if target else set()


async def _announce(db: AsyncSession, task: Task, owner_id: uuid.UUID) -> None:
    """A run's status changed: refresh the task and the project's agent views."""
    await publish(db, Event(type="task.updated", project_id=task.project_id, task_id=task.id))
    await publish_agents_updated(db, owner_id, {task.project_id})


async def _transition(
    db: AsyncSession,
    run: AgentRun,
    to: RunStatus,
    event_kind: str,
    *,
    owner_id: uuid.UUID,
    reason: str | None = None,
    actor_id: uuid.UUID | None = None,
    summary: str | None = None,
    extra: dict | None = None,
) -> None:
    """Move a run to a terminal status, record it on the task, tell the browsers and the workflow engine.

    The single exit from `running`, so the run's MCP token dies here whichever path got us here. For a workflow
    run the caller holds the workflow lock (`_lock_workflow_of`) before the run lock."""
    run.status = to
    run.mcp_token_hash = None
    run.reason = reason
    run.finished_at = _now()
    # ADM-2: an agent session stopped, however it ended
    await audit.record(db, "agent_run.ended", actor_id=actor_id, target_type="agent_run", target_id=run.id,
                       data={"status": str(to), "reason": reason})
    if summary is not None:
        run.summary = summary
    if run.cron_run_id is not None:
        # a cron's run: no task thread; the cron's run history says what came of it
        from app.crons import turns as cron_turns  # local: crons imports this module

        await publish_agents_updated(db, owner_id, set())
        await cron_turns.on_run_finished(db, run)
        return
    if run.draft_id is not None:
        # a Knowledge Base draft turn: no task thread; the draft's conversation says what came of it
        from app.kb_drafts import turns  # local: kb_drafts imports this module

        await publish_agents_updated(db, owner_id, set())
        await turns.on_run_finished(db, run)
        return
    if run.question_id is not None:
        # an answering run (§6.6): no task thread to record on; the question moves on instead
        from app.a2a import routing  # local: a2a imports this module

        await publish_agents_updated(db, owner_id, await _answering_projects(db, run))
        await routing.on_answer_run_finished(db, run)
        return
    from app.workflow import instructions  # local: the workflow imports this module

    await instructions.release_on_run_end(db, run)
    task = await db.get(Task, run.task_id)
    data = {"run_id": str(run.id), "agent_id": str(run.agent_id), **(extra or {})}
    if reason:
        data["reason"] = reason
    await record_event(db, task, actor_id, event_kind, data)
    await _announce(db, task, owner_id)
    from app.workflow import engine  # the engine imports this module

    await engine.on_run_finished(db, run)  # a workflow run's end moves its workflow on (no-op otherwise)


async def _lock_workflow_of(db: AsyncSession, run: AgentRun) -> None:
    """For a workflow run, take its task's workflow lock before the run's own: the engine's lock order
    (app/workflow/engine.py), since ending the run moves the workflow on under both."""
    if run.workflow_role is not None:
        from app.workflow import engine

        await engine.lock_workflow(db, run.task_id)


async def _lock_question_of(db: AsyncSession, question_id: uuid.UUID | None) -> None:
    """For an answering run, take its question's lock before the run's own: the order of a human answer, a
    withdrawal and submit_answer (app/a2a/service.py), since ending the run moves the question on."""
    if question_id is not None:
        from app.a2a.models import Question  # local: a2a imports this module

        await db.execute(select(Question.id).where(Question.id == question_id).with_for_update())


async def _lock_draft_of(db: AsyncSession, draft_id: uuid.UUID | None) -> None:
    """For a Knowledge Base draft run, take its draft's lock before the run's own: the order of the draft's routes
    (app/kb_drafts), since ending the run writes to the draft."""
    if draft_id is not None:
        await db.execute(select(KbDraft.id).where(KbDraft.id == draft_id).with_for_update())


async def _lock_cron_run_of(db: AsyncSession, cron_run_id: uuid.UUID | None) -> None:
    """For a cron's run, take its CronRun's lock before the run's own: the scheduler's order (app/crons/scheduler.py),
    since ending the run writes to it."""
    if cron_run_id is not None:
        from app.crons.models import CronRun  # local: crons imports this module

        await db.execute(select(CronRun.id).where(CronRun.id == cron_run_id).with_for_update())


async def _claim_next(
    db: AsyncSession, agent_id: uuid.UUID, owner_id: uuid.UUID, token_id: uuid.UUID, welcomed: int | None = None
) -> AgentRun | None:
    """Under the agent lock, mark its oldest queued run running and COMMIT, if a slot is free.

    The agent row is locked FOR NO KEY UPDATE (serialises concurrent dispatches so max_concurrent_runs
    cannot be overshot) and the run row FOR UPDATE SKIP LOCKED. A queued run whose task already has a running
    run is skipped (one active run per task; the workflow engine already refuses a second one). The commit comes before
    run_start is sent: a run the runner has can never be rolled back to queued and sent twice. `welcomed`: the limit
    the runner was last welcomed with; a raised one waits for its welcome, or the runner would answer busy."""
    agent = (
        await db.execute(
            select(Agent)
            # the agent's link decides, under its lock: a machine whose welcome still lists an agent that was
            # just linked elsewhere must not be given its run
            .where(Agent.id == agent_id, Agent.owner_id == owner_id, Agent.runner_token_id == token_id)
            .with_for_update(key_share=True)
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if agent is None:
        await db.rollback()
        return None
    running = await db.scalar(
        select(func.count()).select_from(AgentRun).where(
            AgentRun.agent_id == agent.id, AgentRun.status == RunStatus.running
        )
    )
    run = None
    # a runner without model/1 would start an agent with a chosen model or effort on the defaults: its runs wait
    model_ok = not (agent.model or agent.effort) or registry.agent_supports(agent.id, MODEL_CAPABILITY)
    # a runner without omp/1 cannot start OMP: its runs wait for one that can
    model_ok = model_ok and (agent.program != AgentProgram.omp or registry.agent_supports(agent.id, OMP_CAPABILITY))
    limit = agent.max_concurrent_runs if welcomed is None else min(agent.max_concurrent_runs, welcomed)
    if model_ok and limit > (running or 0):
        # a runner without workflow/1 leaves workflow and answering runs queued (they need the MCP run token); one
        # without branch/1 leaves every task run queued (it would start the task's branch from whatever is checked out)
        workflow = registry.agent_supports(agent.id, WORKFLOW_CAPABILITY)
        branch = registry.agent_supports(agent.id, BRANCH_CAPABILITY)
        # one without images/1 leaves runs whose task has images the agent never had: it could not show them
        images = registry.agent_supports(agent.id, IMAGES_CAPABILITY)
        # one without drafts/1 leaves Knowledge Base draft runs queued (it has no folder of the draft to work in)
        drafts = registry.agent_supports(agent.id, DRAFTS_CAPABILITY)
        # one without crons/1 leaves cron runs queued (it has no cron worktree to run them in)
        crons = registry.agent_supports(agent.id, CRONS_CAPABILITY)
        # one without stagemodel/1 leaves runs of a stage with its own model or effort queued: it would use the agent's
        stages = [r.value for r in overriding_roles(agent)]
        stage_models = registry.agent_supports(agent.id, STAGE_MODEL_CAPABILITY) or not stages
        task_run = AgentRun.task_id.is_not(None)
        runnable = and_(
            true() if workflow else and_(AgentRun.workflow_role.is_(None), task_run),
            true() if branch else ~task_run,
            true() if images else ~image_delivery.undelivered_for_run(),
            true() if drafts else AgentRun.draft_id.is_(None),
            true() if crons else AgentRun.cron_run_id.is_(None),
            true() if stage_models else or_(AgentRun.workflow_role.is_(None), AgentRun.workflow_role.not_in(stages)),
        )
        sibling = aliased(AgentRun)
        task_running = (
            select(sibling.id)
            .where(sibling.task_id == AgentRun.task_id, sibling.status == RunStatus.running)
            .exists()
        )
        question_running = (
            select(sibling.id)
            .where(sibling.question_id == AgentRun.question_id, sibling.status == RunStatus.running)
            .exists()
        )
        draft_running = (
            select(sibling.id)
            .where(sibling.draft_id == AgentRun.draft_id, sibling.status == RunStatus.running)
            .exists()
        )
        cron_run_running = (
            select(sibling.id)
            .where(sibling.cron_run_id == AgentRun.cron_run_id, sibling.status == RunStatus.running)
            .exists()
        )
        run = (
            await db.execute(
                select(AgentRun)
                .where(AgentRun.agent_id == agent.id, AgentRun.status == RunStatus.queued, ~task_running,
                       ~question_running, ~draft_running, ~cron_run_running,
                       # a run waiting for its late sections goes once they are in (late_context)
                       AgentRun.context_at.is_(None),
                       runnable)
                .order_by(AgentRun.created_at, AgentRun.id)
                .limit(1)
                .with_for_update(skip_locked=True)
                .execution_options(populate_existing=True)
            )
        ).scalar_one_or_none()
    if run is not None:
        run.status = RunStatus.running
        run.started_at = _now()
    await db.commit()
    return run


async def _session_had_choice(db: AsyncSession, session_ref: str | None) -> bool:
    """Whether the last run of this agent session was started on a model choice of its own."""
    if not session_ref:
        return False
    choice = await db.scalar(
        select(AgentRun.model_choice).where(AgentRun.session_ref == session_ref)
        .order_by(AgentRun.created_at.desc()).limit(1)
    )
    return choice is not None


async def _approved_body(db: AsyncSession, task_id: uuid.UUID, kind: DocKind) -> str | None:
    return await db.scalar(
        select(WorkflowDocument.body_md)
        .where(
            WorkflowDocument.task_id == task_id,
            WorkflowDocument.kind == kind,
            WorkflowDocument.status == DocStatus.approved,
        )
        .order_by(WorkflowDocument.version.desc())
        .limit(1)
    )


def _git_state(state) -> dict:
    """A git state as stored: `uncommitted` only when the runner said (an older one can't)."""
    return state.model_dump(mode="json", exclude={"uncommitted"} if state.uncommitted is None else None)


async def _v2_start_fields(db: AsyncSession, run: AgentRun, task: Task, task_key: str) -> dict:
    """The run_start fields for a workflow run. Issues the run's MCP token: the caller holds the run row
    lock and sends right after, and must clear the hash again if the send fails."""
    role = RunRole(run.workflow_role)
    fields: dict = {
        "role": role.value,
        "stage": run.stage,
        "step": run.step,
        "resume_session_id": run.resume_session_ref,
        "resume_prompt": run.resume_prompt,
        "mcp": McpAccess(url=get_settings().public_url.rstrip("/") + "/api/mcp", token=issue_run_token(run)),
        "report_uncommitted": True,
    }
    design = plan = None
    if role in DOC_ROLES:
        design = await _approved_body(db, task.id, DocKind.design)
        plan = await _approved_body(db, task.id, DocKind.plan)
        fields["files"] = [
            RunFile(path=f".megoocolab/{name}.md", content=body)
            for name, body in (("design", design), ("plan", plan))
            if body is not None
        ]
    if role == RunRole.finish and (await db.get(Project, task.project_id)).commit_docs_to_repo:
        fields["repo_files"] = [
            RunFile(path=f"docs/superpowers/{folder}/{task_key}-{name}.md", content=body)
            for folder, name, body in (("specs", "design", design), ("plans", "plan", plan))
            if body is not None
        ]
        fields["commit_message"] = f"docs: {task_key} design and plan"
    return fields


async def _send_start(db: AsyncSession, conn: RunnerConn, agent_id: uuid.UUID, run: AgentRun) -> bool:
    """Send run_start for a run already committed as running. False if the connection is gone, in which
    case the run goes back to queued.

    The run row stays locked from the re-check until the commit after the send, so a cancel_run that
    lands after the claim either committed first (the run is no longer running: nothing is sent) or
    waits, then finds the run in conn.run_ids and sends run_cancel after run_start."""
    await _lock_workflow_of(db, run)
    await _lock_draft_of(db, run.draft_id)
    await _lock_cron_run_of(db, run.cron_run_id)
    run = await _lock_run(db, run.id)
    if run is None or run.status != RunStatus.running:  # cancelled between the claim and now
        await db.commit()
        return True
    if run.question_id is not None:
        return await _send_answer_start(db, conn, agent_id, run)
    if run.draft_id is not None:
        return await _send_draft_start(db, conn, agent_id, run)
    if run.cron_run_id is not None:
        return await _send_cron_start(db, conn, agent_id, run)
    row = (
        await db.execute(
            select(Task, Project.key, AgentBinding.local_path, Agent.owner_id)
            .join(Project, Project.id == Task.project_id)
            .join(Agent, Agent.id == agent_id)
            .outerjoin(
                AgentBinding,
                (AgentBinding.project_id == Task.project_id) & (AgentBinding.agent_id == agent_id),
            )
            .where(Task.id == run.task_id)
        )
    ).one()
    task, project_key, local_path, owner_id = row
    if local_path is None:  # the binding was removed while the run waited
        await _transition(db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id, reason="agent_not_bound")
        await db.commit()
        return True
    if await db.scalar(select(Agent.id).where(Agent.id == agent_id, owner_can_access(task.project_id))) is None:
        # the owner left the project while the run waited: its task must not reach their laptop
        await _transition(db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id, reason="owner_lost_access")
        await db.commit()
        return True
    task_key = f"{project_key}-{task.number}"
    from app.workflow import instructions  # local: the workflow imports this module

    # a resumed session may not have seen what other sessions were told: it gets every delivered message again. Not
    # a freestyle turn: it resumes the one conversation, which has seen them all (only the new ones go)
    resumed = bool(run.workflow_role and run.resume_session_ref)
    again = resumed and not instructions.is_freestyle(run)
    earlier = await instructions.kept_in_mind(db, task) if again else None
    # waiting messages for the agent go out with this run: the workflow lock is held, so none can slip between
    new_instructions, given = await instructions.take_waiting(db, run, task)
    prompt = run.prompt
    images: list = []
    try:
        v2 = await _v2_start_fields(db, run, task, task_key) if run.workflow_role else {}
        if run.workflow_role and STAGE_MODEL_CAPABILITY in conn.capabilities:
            # the run's stage may have its own model and effort (none: run_start goes as before)
            choice = run_model(agent := await db.get(Agent, agent_id), RunRole(run.workflow_role))
            if choice is None and resumed and await _session_had_choice(db, run.resume_session_ref):
                # an earlier run put this session on a stage's model, since cleared: back to the agent's own
                choice = RunModelChoice(model=agent.model or "", effort=agent.effort or "")
            v2["model_choice"] = choice
            run.model_choice = choice.model_dump() if choice else None
        if resumed and (earlier or new_instructions):
            v2["resume_prompt"] = "\n\n".join(p for p in (run.resume_prompt, earlier, new_instructions) if p)
        elif new_instructions:
            prompt = f"{prompt}\n\n{new_instructions}"
        if run.workflow_role:
            images, section = await image_delivery.images_for_start(db, run, task, resumed=resumed, given=given)
            if images:
                if IMAGES_CAPABILITY in conn.capabilities:
                    v2["images"] = image_delivery.run_images(images)
                else:  # only images the agent already had get here (_claim_next): it is told their names
                    section, images = image_delivery.names_only(images), []
                if resumed:
                    v2["resume_prompt"] = "\n\n".join(p for p in (v2.get("resume_prompt"), section) if p)
                else:
                    prompt = f"{prompt}\n\n{section}"
        secret_names: list[str] = []
        if run.workflow_role:
            prompt, secret_names = await secret_delivery.add_to_start(db, run, conn, prompt, v2)
        repos = await db.execute(
            select(ProjectRepository.url, ProjectRepository.default_branch)
            .where(ProjectRepository.project_id == task.project_id)
            .order_by(ProjectRepository.created_at, ProjectRepository.id)
        )
        branch = RunBranch(
            branch_from=task.branch_from or "",
            start_branch=task.start_branch or "",
            repositories=[RunBranchRepo(url=url, default_branch=default) for url, default in repos],
        )
        message = RunStart(
            run_id=run.id,
            agent_id=agent_id,
            task=RunTask(
                key=task_key, title=task.title, description_md=task.description_md, project_key=project_key
            ),
            local_path=local_path,
            policy=run.policy,
            prompt=prompt,
            branch=branch,
            **v2,
        )
    except ValueError:  # e.g. the documents are too large to hand to the runner
        log.exception("run %s: building run_start failed", run.id)
        await _transition(db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id, reason="invalid_run_files")
        await db.commit()
        return True
    # a plan-2 style run keeps the v1 shape
    payload = (
        message.model_dump(mode="json")
        if run.workflow_role
        else message.model_dump(mode="json", exclude=V2_START_FIELDS)
    )
    conn.run_ids.add(run.id)
    try:
        await conn.send(payload)
    except RunnerClosed:
        conn.run_ids.discard(run.id)
        await instructions.release(db, given)
        run.status = RunStatus.queued
        run.started_at = None
        run.mcp_token_hash = None
        await db.commit()
        return False
    image_delivery.mark_sent(images, run.id)
    await record_event(db, task, None, "agent_run_started", {"run_id": str(run.id), "agent_id": str(agent_id)})
    await _audit_started(db, run, owner_id)
    await secret_delivery.audit_delivery(db, run, secret_names)
    await _announce(db, task, owner_id)
    await db.commit()
    return True


async def _audit_started(db: AsyncSession, run: AgentRun, owner_id: uuid.UUID | None) -> None:
    """ADM-2: an agent session started (the run reached the runner)."""
    await audit.record(db, "agent_run.started", actor_id=run.requested_by, target_type="agent_run", target_id=run.id,
                       data={"agent_id": str(run.agent_id), "owner_id": str(owner_id) if owner_id else None,
                             "task_id": str(run.task_id) if run.task_id else None,
                             "question_id": str(run.question_id) if run.question_id else None,
                             "draft_id": str(run.draft_id) if run.draft_id else None,
                             "cron_run_id": str(run.cron_run_id) if run.cron_run_id else None,
                             "role": "answer" if run.question_id else "kb_draft" if run.draft_id
                             else "cron" if run.cron_run_id else run.workflow_role})


async def _send_answer_start(db: AsyncSession, conn: RunnerConn, agent_id: uuid.UUID, run: AgentRun) -> bool:
    """run_start for an answering run (§6.6): read-only, a synthetic task key, the run's MCP token."""
    from app.a2a import routing  # local: a2a imports this module

    return await _send_targeted_start(db, conn, agent_id, run, routing.start_fields, routing.NotSupported,
                                      await _answering_projects(db, run))


async def _send_draft_start(db: AsyncSession, conn: RunnerConn, agent_id: uuid.UUID, run: AgentRun) -> bool:
    """run_start for a Knowledge Base draft run: read-only, a synthetic task key, the run's MCP token, the draft."""
    from app.kb_drafts import turns  # local: kb_drafts imports this module

    return await _send_targeted_start(db, conn, agent_id, run, turns.start_fields, turns.NotSupported, set())


async def _send_cron_start(db: AsyncSession, conn: RunnerConn, agent_id: uuid.UUID, run: AgentRun) -> bool:
    """run_start for a cron's run: workspace commands in the cron's own worktree, reset to the default branch."""
    from app.crons import turns as cron_turns  # local: crons imports this module

    return await _send_targeted_start(db, conn, agent_id, run, cron_turns.start_fields, cron_turns.NotSupported, set())


async def _send_targeted_start(
    db: AsyncSession, conn: RunnerConn, agent_id: uuid.UUID, run: AgentRun, start_fields, not_supported,
    project_ids: set[uuid.UUID],
) -> bool:
    """run_start for a run without a task (a question or a draft), from its own start_fields."""
    owner_id = await db.scalar(select(Agent.owner_id).where(Agent.id == agent_id))
    try:
        task, local_path, v2 = await start_fields(db, run)
    except not_supported as exc:
        await _transition(db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id,
                          reason=str(exc) or "not_supported")
        await db.commit()
        return True
    prompt, secret_names = await secret_delivery.add_to_start(db, run, conn, run.prompt, v2)
    message = RunStart(run_id=run.id, agent_id=agent_id, task=task, local_path=local_path, policy=run.policy,
                       prompt=prompt, **v2)
    conn.run_ids.add(run.id)
    try:
        await conn.send(message.model_dump(mode="json"))
    except RunnerClosed:
        conn.run_ids.discard(run.id)
        run.status = RunStatus.queued
        run.started_at = None
        run.mcp_token_hash = None
        await db.commit()
        return False
    await _audit_started(db, run, owner_id)
    await secret_delivery.audit_delivery(db, run, secret_names)
    await publish_agents_updated(db, owner_id, project_ids)
    await db.commit()
    return True


async def dispatch_pending(db: AsyncSession, owner_id: uuid.UUID) -> None:
    """Send run_start for each available agent's oldest queued runs, up to its free slots.

    Commits the session it is given (claim, then send, then record), so call it with a session of its own.
    The owner's queued runs get their late prompt sections (Knowledge Base, Memory) first, with no row lock held.
    """
    from app.agent_runs.late_context import fill_pending  # local: late_context imports the workflow modules, which import this one

    await fill_pending(owner_id)
    for conn in registry.conns_for_user(owner_id):  # each of the owner's machines
        await _send_pending(db, conn, owner_id)
    # a run that could not be started ends here, and its question may have gone to another owner's agent
    from app.workflow import engine  # local: the engine imports this module

    await engine.dispatch_queued(db)


async def _send_pending(db: AsyncSession, conn: RunnerConn, owner_id: uuid.UUID) -> None:
    for agent_id in sorted(conn.available):
        while True:
            run = await _claim_next(db, agent_id, owner_id, conn.token_id, conn.run_limits.get(agent_id))
            if run is None:
                break
            if not await _send_start(db, conn, agent_id, run):
                return  # the connection died: everything else stays queued


async def _lock_run(db: AsyncSession, run_id: uuid.UUID) -> AgentRun | None:
    return (
        await db.execute(
            select(AgentRun)
            .where(AgentRun.id == run_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()


async def cancel_run(db: AsyncSession, user: User, run: AgentRun) -> None:
    """Queued: cancelled now. Running with a live runner: run_cancel is sent and the run is closed when its
    run_finished arrives. Running with the runner gone: cancelled now."""
    agent = await db.get(Agent, run.agent_id)
    if run.cron_run_id is not None:
        # a cron's run: the project's managers, the agent's owner or an admin may stop it
        from app.crons.models import Cron, CronRun  # local: crons imports this module
        from app.projects.access import require_manage

        project_id = await db.scalar(
            select(Cron.project_id).join(CronRun, CronRun.cron_id == Cron.id).where(CronRun.id == run.cron_run_id)
        )
        if user.role != Role.admin and (agent is None or agent.owner_id != user.id):
            await require_manage(db, user, await db.get(Project, project_id))
        await _lock_cron_run_of(db, run.cron_run_id)
    elif run.draft_id is not None:
        # a draft turn: the draft's person, the agent's owner or an admin may stop it
        if user.role != Role.admin and user.id != run.requested_by and (agent is None or agent.owner_id != user.id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")
        await _lock_draft_of(db, run.draft_id)
    elif run.question_id is not None:
        # an answering run (§6.6) has no task: its agent's owner or an admin may stop it
        if user.role != Role.admin and (agent is None or agent.owner_id != user.id):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")
        await _lock_question_of(db, run.question_id)
    else:
        task = await db.get(Task, run.task_id)
        project = await db.get(Project, task.project_id)
        if not await can_use_agent(db, user, agent, project):
            raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")
    await _lock_workflow_of(db, run)
    run = await _lock_run(db, run.id)
    if run.status not in ACTIVE_STATUSES:
        raise HTTPException(status.HTTP_409_CONFLICT, "run_not_active")
    run.cancelled_by = user.id  # the actor of the cancelled event, whenever the run is closed
    if run.status == RunStatus.running:
        conn = registry.conn_for_run(run.id)
        if conn is not None:
            try:
                await conn.send(RunCancel(run_id=run.id))
                return
            except RunnerClosed:
                pass
    await _transition(
        db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=agent.owner_id, actor_id=user.id
    )


async def cancel_waiting_run(db: AsyncSession, run: AgentRun, reason: str) -> None:
    """A run no agent took in time is cancelled before it starts (the caller holds the target's lock)."""
    run = await _lock_run(db, run.id)
    if run is None or run.status != RunStatus.queued:
        return
    owner_id = await db.scalar(select(Agent.owner_id).where(Agent.id == run.agent_id))
    await _transition(db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, reason=reason)


async def stop_run(db: AsyncSession, run: AgentRun, reason: str) -> None:
    """A running run is stopped without a person asking (a cron's time limit): run_cancel to its runner, and the run
    closes when run_finished arrives; with the runner gone, it is cancelled now."""
    run = await _lock_run(db, run.id)
    if run is None or run.status not in ACTIVE_STATUSES:
        return
    conn = registry.conn_for_run(run.id)
    if run.status == RunStatus.running and conn is not None:
        try:
            await conn.send(RunCancel(run_id=run.id))
            return
        except RunnerClosed:
            pass
    owner_id = await db.scalar(select(Agent.owner_id).where(Agent.id == run.agent_id))
    await _transition(db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, reason=reason)


async def _lock_runs_one_by_one(
    db: AsyncSession, statuses: tuple[RunStatus, ...], *where
) -> AsyncIterator[tuple[AgentRun, uuid.UUID]]:
    """Yield the runs in `statuses` that match `where`, with their agent's owner, each locked in the engine's
    order (its workflow, then the run) and in task id order. A run whose status changed meanwhile is skipped."""
    candidates = (
        await db.execute(
            select(AgentRun.id, AgentRun.task_id, AgentRun.question_id, AgentRun.draft_id, AgentRun.cron_run_id,
                   AgentRun.workflow_role, Agent.owner_id)
            .join(Agent, Agent.id == AgentRun.agent_id)
            .where(AgentRun.status.in_(statuses), *where)
            .order_by(AgentRun.task_id, AgentRun.created_at, AgentRun.id)
        )
    ).all()
    for run_id, task_id, question_id, draft_id, cron_run_id, role, owner_id in candidates:
        if role is not None:
            from app.workflow import engine

            await engine.lock_workflow(db, task_id)
        await _lock_question_of(db, question_id)
        await _lock_draft_of(db, draft_id)
        await _lock_cron_run_of(db, cron_run_id)
        run = await _lock_run(db, run_id)
        if run is not None and run.status in statuses:
            yield run, owner_id


async def fail_disconnected_runs(db: AsyncSession, conn: RunnerConn) -> None:
    """The runner is gone: its running runs fail with runner_disconnected, or, if the server closed the
    socket because the token or user was revoked (4401), are cancelled with runner_unauthorized. If a newer
    connection already took over, only the runs this connection was given are touched."""
    superseded = registry.conn_for_token(conn.token_id) is not None
    # this machine's runs: its agents', and the ones it was given (a revoke unlinks the agents before the close)
    mine = or_(Agent.runner_token_id == conn.token_id, AgentRun.id.in_(conn.run_ids))
    async for run, owner_id in _lock_runs_one_by_one(
        db, (RunStatus.running,), Agent.owner_id == conn.user_id, mine
    ):
        if superseded and run.id not in conn.run_ids:
            continue
        if registry.conn_for_run(run.id) is not None:  # the runner came back and claimed it (runs_held)
            continue
        await _end_disconnected_run(db, run, owner_id, unauthorized=conn.close_code == CLOSE_UNAUTHORIZED)


async def _end_disconnected_run(
    db: AsyncSession, run: AgentRun, owner_id: uuid.UUID, *, unauthorized: bool = False
) -> None:
    """A running run whose runner is gone: a requested cancel completes; after a 4401 it is cancelled
    (runner_unauthorized); otherwise it fails with runner_disconnected and the agent_offline notification."""
    if run.cancelled_by is not None:  # a user asked for the cancel: the runner going away completes it
        await _transition(
            db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, actor_id=run.cancelled_by
        )
    elif unauthorized:
        await _transition(
            db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, reason="runner_unauthorized"
        )
    else:
        await _transition(
            db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id, reason="runner_disconnected"
        )
        await _notify_offline(db, run)


async def fail_held_runs(db: AsyncSession, token_id: uuid.UUID, user_id: uuid.UUID, run_ids: set[uuid.UUID]) -> None:
    """A runner's grace period ran out: its running runs that no live connection holds end as on a disconnect. The
    remembered run ids count even if a revoke unlinked their agents meanwhile."""
    mine = or_(Agent.runner_token_id == token_id, AgentRun.id.in_(run_ids))
    async for run, owner_id in _lock_runs_one_by_one(db, (RunStatus.running,), Agent.owner_id == user_id, mine):
        if registry.conn_for_run(run.id) is not None:
            continue
        await _end_disconnected_run(db, run, owner_id)


async def claim_held_runs(db: AsyncSession, conn: RunnerConn, run_ids: list[uuid.UUID]) -> list[uuid.UUID]:
    """runs_held: the listed runs this machine may still hold (running, of the owner's agent linked to its token)
    become this connection's. The others are returned in the order listed, for run_cancel."""
    if not run_ids:
        return []
    held = set((await db.execute(
        select(AgentRun.id).join(Agent, Agent.id == AgentRun.agent_id).where(
            AgentRun.id.in_(set(run_ids)), AgentRun.status == RunStatus.running,
            Agent.runner_token_id == conn.token_id, Agent.owner_id == conn.user_id)
    )).scalars())
    conn.run_ids |= held
    return [r for r in dict.fromkeys(run_ids) if r not in held]


async def running_runs_by_token(db: AsyncSession) -> dict[tuple[uuid.UUID, uuid.UUID], set[uuid.UUID]]:
    """Running runs of agents linked to a runner token, by (token id, owner id)."""
    rows = await db.execute(
        select(Agent.runner_token_id, Agent.owner_id, AgentRun.id).join(Agent, Agent.id == AgentRun.agent_id)
        .where(AgentRun.status == RunStatus.running, Agent.runner_token_id.is_not(None)))
    out: dict[tuple[uuid.UUID, uuid.UUID], set[uuid.UUID]] = {}
    for token_id, owner_id, run_id in rows.all():
        out.setdefault((token_id, owner_id), set()).add(run_id)
    return out


async def _notify_offline(db: AsyncSession, run: AgentRun) -> None:
    """A task run lost its runner mid-task (NOT-1): the requester, the task's assignee and its watchers."""
    if run.task_id is None:
        return
    task = await db.get(Task, run.task_id)
    project = await db.get(Project, task.project_id)
    watchers = (await db.execute(select(task_watchers.c.user_id).where(task_watchers.c.task_id == task.id))).scalars()
    key = f"{project.key}-{task.number}"
    await notifications.notify(
        db, [run.requested_by, task.assignee_user_id, *watchers], Kind.agent_offline,
        title=f"{key}: the agent went offline mid-task", body=task.title,
        link=f"/projects/{project.key}/board?task={key}", task_id=task.id, project_id=project.id,
    )


async def fail_unclaimed_runs(db: AsyncSession, conn: RunnerConn) -> None:
    """On hello: running runs of this machine's agents that this connection was not given (left over from a
    server restart or an earlier connection) can never finish, so they fail with runner_disconnected."""
    async for run, owner_id in _lock_runs_one_by_one(
        db, (RunStatus.running,), Agent.owner_id == conn.user_id, Agent.runner_token_id == conn.token_id
    ):
        if run.id in conn.run_ids:
            continue
        await _end_lost_run(db, run, owner_id)


async def fail_orphaned_runs(db: AsyncSession) -> None:
    """At startup: running runs of unlinked agents (left over from before agents had machines) can never be
    claimed by a runner, so they fail with runner_disconnected."""
    async for run, owner_id in _lock_runs_one_by_one(db, (RunStatus.running,), Agent.runner_token_id.is_(None)):
        await _end_lost_run(db, run, owner_id)


async def _end_lost_run(db: AsyncSession, run: AgentRun, owner_id: uuid.UUID) -> None:
    """A running run no runner holds: a requested cancel completes, anything else fails."""
    if run.cancelled_by is not None:
        await _transition(
            db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, actor_id=run.cancelled_by
        )
    else:
        await _transition(
            db, run, RunStatus.failed, "agent_run_failed", owner_id=owner_id, reason="runner_disconnected"
        )


async def stop_runs_before_delete(db: AsyncSession, task_ids, question_ids=()) -> None:
    """These tasks (and these questions) are about to be deleted, and their runs with them in the cascade. Queued
    runs simply go; running ones get run_cancel on the owner's runner so no agent keeps working unobserved (its
    later run_finished, for a run that no longer exists, is ignored). `task_ids` and `question_ids` are lists or
    selects of ids; answering runs belong to a question, not a task.

    The run rows are locked: a dispatch in flight finishes its send first (and the cancel follows it), and
    a queued run cannot be claimed and started before the delete commits."""
    # Lock the tasks first, FOR NO KEY UPDATE (the mode the workflow engine takes, so the two serialise): an
    # enqueue racing this delete either committed its run (seen below) or finds the task gone (404). Not FOR UPDATE:
    # that would conflict with the FOR KEY SHARE that every TaskEvent insert (FK check) takes on the task
    # while holding a run row lock, and the two sides would deadlock.
    await db.execute(
        select(Task.id).where(Task.id.in_(task_ids)).order_by(Task.id).with_for_update(key_share=True)
    )
    # then their workflows (the engine's lock order): the cascade deletes those rows too
    await db.execute(
        select(TaskWorkflow.task_id)
        .where(TaskWorkflow.task_id.in_(task_ids))
        .order_by(TaskWorkflow.task_id)
        .with_for_update()
    )
    rows = (
        await db.execute(
            select(AgentRun, Agent.owner_id, func.coalesce(Task.project_id, Question.target_project_id))
            .join(Agent, Agent.id == AgentRun.agent_id)
            .outerjoin(Task, Task.id == AgentRun.task_id)
            .outerjoin(Question, Question.id == AgentRun.question_id)
            .where(or_(AgentRun.task_id.in_(task_ids), AgentRun.question_id.in_(question_ids)),
                   AgentRun.status.in_(ACTIVE_STATUSES))
            .with_for_update(of=AgentRun)
            .execution_options(populate_existing=True)
        )
    ).all()
    affected: dict[uuid.UUID, set[uuid.UUID]] = {}
    for run, owner_id, project_id in rows:
        affected.setdefault(owner_id, set()).add(project_id)
        if run.status != RunStatus.running:
            continue
        conn = registry.conn_for_run(run.id)
        if conn is not None:
            try:
                await conn.send(RunCancel(run_id=run.id))
            except RunnerClosed:
                pass
    for owner_id, project_ids in affected.items():
        await publish_agents_updated(db, owner_id, project_ids)


async def cancel_user_runs(db: AsyncSession, user_id: uuid.UUID) -> None:
    """Deactivation: cancel the user's queued and running runs, on their agents or requested by them.
    Running ones get a best-effort run_cancel on the agent owner's connection.

    A running run on someone else's live runner (the user only requested it) stays running until that
    runner's run_finished ends it, as with cancel_run: the runner still holds the run, so a retry sent
    sooner would find the agent busy, or share the worktree with the run being cancelled. The user's own
    runs end now: their runner's connection is being closed."""
    theirs = (Agent.owner_id == user_id) | (AgentRun.requested_by == user_id)
    async for run, owner_id in _lock_runs_one_by_one(db, ACTIVE_STATUSES, theirs):
        if run.status == RunStatus.running:
            conn = registry.conn_for_run(run.id)
            if conn is not None:
                try:
                    await conn.send(RunCancel(run_id=run.id))
                    if owner_id != user_id:
                        continue
                except RunnerClosed:
                    pass
        await _transition(db, run, RunStatus.cancelled, "agent_run_cancelled", owner_id=owner_id, reason="user_deactivated")


async def runs_out(db: AsyncSession, runs: list[AgentRun]) -> list[RunOut]:
    if not runs:
        return []
    agents = {
        a.id: a
        for a in (await db.execute(select(Agent).where(Agent.id.in_({r.agent_id for r in runs})))).scalars()
    }
    keys = {
        t_id: f"{pkey}-{num}"
        for t_id, pkey, num in await db.execute(
            select(Task.id, Project.key, Task.number)
            .join(Project, Project.id == Task.project_id)
            .where(Task.id.in_({r.task_id for r in runs}))
        )
    }
    return [
        RunOut(
            id=r.id,
            task_key=keys[r.task_id],
            agent=RunAgentOut(id=r.agent_id, name=agents[r.agent_id].name, program=agents[r.agent_id].program),
            policy=r.policy,
            status=r.status,
            workflow_role=r.workflow_role,
            step=r.step,
            reason=r.reason,
            summary=r.summary,
            created_at=r.created_at,
            started_at=r.started_at,
            finished_at=r.finished_at,
        )
        for r in runs
    ]


# ---- run updates: metadata only (BRD NFR-2) ---------------------------------

OUTSIDE_WORKTREE = "<outside worktree>"
MAX_TEXT = 4000
MAX_TITLE = 200
MAX_PLAN_ENTRIES = 50
MAX_PATH = 500
MAX_COMMAND = 100
_TOOL_KINDS = {"read", "edit", "delete", "move", "search", "execute", "think", "fetch", "other"}
_PLAN_STATUS = {"pending", "in_progress", "completed"}
_TOOL_STATUS = {"pending", "in_progress", "completed", "failed"}
_DECISIONS = {"allowed", "denied"}
_DRIVE = re.compile(r"^[A-Za-z]:")


MAX_REPOSITORY_URL = 1000
MAX_MODELS = 50
MAX_MODEL = 100
MAX_EFFORTS = 10
MAX_EFFORT = 40


def _branch(value) -> str | None:
    return value if isinstance(value, str) and valid_branch_name(value) else None


def _pick(fields: dict) -> dict:
    return {k: v for k, v in fields.items() if v is not None}


def _text(value, limit: int) -> str | None:
    return strip_nul(value)[:limit] if isinstance(value, str) else None


def _choice(value, allowed: set[str]) -> str | None:
    return value if isinstance(value, str) and value in allowed else None


def _int(value, *, non_negative: bool = False) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value >= 0 or not non_negative else None


def _safe_path(value) -> str | None:
    """Relative paths without `..` are kept; anything else is replaced, never echoed."""
    if not isinstance(value, str):
        return None
    value = strip_nul(value)
    if (
        not value
        or value.startswith(("/", "\\", "~"))
        or _DRIVE.match(value)
        or ".." in value.replace("\\", "/").split("/")
    ):
        return OUTSIDE_WORKTREE
    return value[:MAX_PATH]


def _first_token(value) -> str | None:
    parts = strip_nul(value).split() if isinstance(value, str) else []
    return parts[0][:MAX_COMMAND] if parts else None


def _plan_entries(value) -> list[dict] | None:
    if not isinstance(value, list):
        return None
    return [
        _pick({"title": _text(e.get("title"), MAX_TITLE), "status": _choice(e.get("status"), _PLAN_STATUS)})
        for e in value[:MAX_PLAN_ENTRIES]
        if isinstance(e, dict)
    ]


def _choices(value, limit: int, length: int) -> list[dict]:
    if not isinstance(value, list):
        return []
    choices = (
        {"value": _text(o.get("value"), length), "name": _text(o.get("name"), length)}
        for o in value
        if isinstance(o, dict)
    )
    return [c for c in choices if c["value"]][:limit]


def _model_options(value) -> list[dict]:
    """The models offered, each with its effort levels."""
    models = _choices(value, MAX_MODELS, MAX_MODEL)
    efforts = {o.get("value"): o.get("efforts") for o in value if isinstance(o, dict)} if models else {}
    return [{**m, "efforts": _choices(efforts.get(m["value"]), MAX_EFFORTS, MAX_EFFORT)} for m in models]


def sanitize_update(kind: str, data: dict) -> dict | None:
    """Keep only the metadata fields allowed for this kind, within their limits. None for unknown kinds."""
    g = data.get
    match kind:
        case "message":
            return _pick({"text": _text(g("text"), MAX_TEXT)})
        case "plan":
            return _pick({"entries": _plan_entries(g("entries"))})
        case "tool":
            return _pick({
                "tool_kind": _choice(g("tool_kind"), _TOOL_KINDS),
                "title": _text(g("title"), MAX_TITLE),
                "status": _choice(g("status"), _TOOL_STATUS),
            })
        case "file_change":
            return _pick({
                "path": _safe_path(g("path")),
                "lines_added": _int(g("lines_added"), non_negative=True),
                "lines_removed": _int(g("lines_removed"), non_negative=True),
            })
        case "command":
            return _pick({"command": _first_token(g("command")), "exit_code": _int(g("exit_code"))})
        case "branch":
            return _pick({
                "start_branch": _branch(g("start_branch")),
                "default_branch": _branch(g("default_branch")),
                "repository_url": _text(g("repository_url"), MAX_REPOSITORY_URL),
            })
        case "model":
            return _pick({
                "value": _text(g("value"), MAX_MODEL), "name": _text(g("name"), MAX_MODEL),
                "effort": _text(g("effort"), MAX_EFFORT), "effort_name": _text(g("effort_name"), MAX_EFFORT),
            })
        case "model_options":
            return {"options": _model_options(g("options"))}
        case "permission":
            return _pick({
                "tool_kind": _choice(g("tool_kind"), _TOOL_KINDS),
                "title": _text(g("title"), MAX_TITLE),
                "decision": _choice(g("decision"), _DECISIONS),
                "reason": _text(g("reason"), MAX_TITLE),
            })
    return None


async def record_start_branch(db: AsyncSession, task: Task, start_branch: str, default_branch: str) -> bool:
    """The runner created the task's branch from `start_branch`; `default_branch` is the repository's. Recorded
    once: later runs, the finish run and the task page read these, so nothing moves the target afterwards. True
    when it recorded."""
    locked = (
        await db.execute(
            select(Task).where(Task.id == task.id).with_for_update().execution_options(populate_existing=True)
        )
    ).scalar_one()
    if locked.start_branch is not None or not start_branch:
        return False
    locked.start_branch = start_branch
    locked.back_merge_into = default_branch if default_branch and default_branch != start_branch else None
    await record_event(db, locked, None, "branch_started",
                       {"start_branch": start_branch, "back_merge_into": locked.back_merge_into})
    return True


async def apply_update(
    db: AsyncSession, conn_user_id: uuid.UUID, run_id: uuid.UUID, seq: int, kind: str, data: dict
) -> None:
    """Store one run update as a task event. Ignored unless the run is running, belongs to this runner's
    user and seq is new. Does not commit."""
    task = await _store_update(db, conn_user_id, run_id, seq, kind, data)
    if task is not None:
        await publish(db, Event(type="task.updated", project_id=task.project_id, task_id=task.id))


async def apply_updates(db: AsyncSession, conn_user_id: uuid.UUID, updates: list[RunUpdate]) -> None:
    """apply_update for a batch, in one transaction: the same checks per update (owner, running, newer seq) and one
    task.updated per task. Each event gets its own time, a microsecond apart, so the activity feed keeps the batch's
    order (now() would give them all the transaction's start). Does not commit."""
    start = await db.scalar(select(func.clock_timestamp()))
    changed: dict[uuid.UUID, Task] = {}
    for i, u in enumerate(updates):
        task = await _store_update(db, conn_user_id, u.run_id, u.seq, u.kind, u.data,
                                   created_at=start + timedelta(microseconds=i))
        if task is not None:
            changed[task.id] = task
    for task in changed.values():
        await publish(db, Event(type="task.updated", project_id=task.project_id, task_id=task.id))


async def _store_update(
    db: AsyncSession, conn_user_id: uuid.UUID, run_id: uuid.UUID, seq: int, kind: str, data: dict,
    created_at: datetime | None = None,
) -> Task | None:
    """apply_update without its task.updated: returns the task whose views changed, if any. created_at, when given,
    is the event's time."""
    clean = sanitize_update(kind, data)
    if clean is None:
        return None
    # one conditional statement: ownership, running, and a strictly newer seq (idempotent on resend)
    claimed = (
        await db.execute(
            update(AgentRun)
            .where(
                AgentRun.id == run_id,
                AgentRun.status == RunStatus.running,
                AgentRun.last_seq < seq,
                AgentRun.agent_id.in_(select(Agent.id).where(Agent.owner_id == conn_user_id)),
            )
            .values(last_seq=seq)
            .returning(AgentRun.task_id, AgentRun.agent_id)
        )
    ).first()
    if claimed is None:
        return None
    if kind == "model_options":  # not progress to show: what the owner can pick from on My agents
        await db.execute(update(Agent).where(Agent.id == claimed.agent_id).values(known_models=clean["options"]))
        agent = await db.get(Agent, claimed.agent_id)
        await publish(db, Event(type="agents.updated", user_id=agent.owner_id))
        return None
    if claimed.task_id is None:
        return None  # an answering run's progress is not stored: its answer is what counts
    task = await db.get(Task, claimed.task_id)
    if kind == "branch":  # not progress to show: where the task's branch started, recorded once
        if await record_start_branch(db, task, clean.get("start_branch") or "", clean.get("default_branch") or ""):
            return task
        return None
    event = {**clean, "run_id": str(run_id), "agent_id": str(claimed.agent_id)}
    ev = await record_event(db, task, None, f"agent_{kind}", event)
    if created_at is not None:
        ev.created_at = created_at
    return task


async def finish_run(
    db: AsyncSession,
    conn_user_id: uuid.UUID,
    run_id: uuid.UUID,
    outcome: str,
    summary: str,
    error: str | None,
    finished: RunFinished | None = None,
) -> None:
    """The runner reports the end of a run. A running run takes the outcome; a run already terminal (e.g.
    cancelled by deactivation) keeps its status and only gets finished_at and summary if they are empty.
    Commits, then dispatches the owner's pending runs."""
    peek = (
        await db.execute(
            select(AgentRun.task_id, AgentRun.question_id, AgentRun.draft_id, AgentRun.cron_run_id,
                   AgentRun.workflow_role)
            .where(AgentRun.id == run_id)
        )
    ).first()
    if peek is not None and peek.workflow_role is not None:
        # the engine's lock order: the task (a completed run may move the card), its workflow, then the run
        from app.workflow import engine

        await engine.lock_task_row(db, peek.task_id)
        await engine.lock_workflow(db, peek.task_id)
    if peek is not None:
        await _lock_question_of(db, peek.question_id)
        await _lock_draft_of(db, peek.draft_id)
        await _lock_cron_run_of(db, peek.cron_run_id)
    run = await _lock_run(db, run_id)
    if run is None:  # deleted with its task: the slot it held is free, so the owner's queue moves on
        await db.rollback()
        async with SessionLocal() as dispatch_db:
            await dispatch_pending(dispatch_db, conn_user_id)
            await dispatch_db.commit()
        return
    agent = await db.get(Agent, run.agent_id)
    if agent is None or agent.owner_id != conn_user_id or run.status == RunStatus.queued:
        await db.rollback()
        return
    summary = strip_nul(summary)[:2000]
    if finished is not None:  # protocol v2: the agent session and the worktree's git state
        if finished.session_id:
            run.session_ref = finished.session_id
        if finished.git_before is not None:
            run.git_before = _git_state(finished.git_before)
        if finished.git_after is not None:
            run.git_after = _git_state(finished.git_after)
    if run.status == RunStatus.running:
        reason = None
        if outcome == "failed":
            # a known runner failure code is the reason; any other runner text is logged, not stored (it is not
            # allowed metadata)
            reason = error if error in RUNNER_FAILURE_CODES else "agent_error"
            log.warning("run %s failed on the runner: %.200s", run.id, strip_nul(error or ""))
        elif outcome == "completed" and run.question_id is not None and error in TOOL_DENIED_REASONS:
            reason = error
        await _transition(
            db, run, RunStatus(outcome), f"agent_run_{outcome}", owner_id=agent.owner_id,
            actor_id=run.cancelled_by if outcome == "cancelled" else None,
            reason=reason, summary=summary, extra={"summary": summary},
        )
    else:
        run.finished_at = run.finished_at or _now()
        run.summary = run.summary or summary
        if run.workflow_role is not None:
            # a late report still carries the agent session (e.g. paused while the runner was away); the
            # engine stores it and, the run being handled already, changes nothing else
            from app.workflow import engine

            await engine.on_run_finished(db, run)
    if run.task_id is not None:
        # local: memory imports the task modules
        from app.memory.sources import queue_extract

        await queue_extract(db, "run", run.id)
    await db.commit()
    async with SessionLocal() as dispatch_db:
        await dispatch_pending(dispatch_db, agent.owner_id)
        await dispatch_db.commit()
    from app.workflow import engine  # local: the engine imports this module

    await engine.dispatch_queued(db)  # a question this run left unanswered may have gone to another agent
