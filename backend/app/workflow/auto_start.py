"""Auto-start (MC-307): when a sprint task's workflow finishes and its work is merged, the first eligible card of the
To-do column (the last `before` column) of the same active sprint moves to the first working column and its agent
starts, on behalf of the person who turned the project option on (`Project.auto_start_by`).

The finish only records a request (`request`), in a savepoint, so it can never undo the finish; a pull request seen
merged after the finish turns a waiting request pending (`on_merged`). The API process runs the rule
(`auto_start_loop`), where the runner connections live: each request once, in a transaction of its own."""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime

from fastapi import HTTPException
from sqlalchemy import func, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.auth.models import User, UserStatus
from app.core.db import SessionLocal
from app.git.models import PR_BACK_MERGE, PR_MAIN, TaskPullRequest
from app.projects.models import BoardColumn, ColumnCategory, Project, ProjectStatus
from app.sprints.models import Sprint, SprintState
from app.tasks.models import LinkKind, Task, TaskLink
from app.tasks.service import task_changed
from app.tasks.visibility import on_board
from app.workflow import board, engine
from app.workflow.finish import OUTCOME_OF
from app.workflow.models import (
    AutoStartRequest,
    AutoStartState,
    FinishingOption,
    TaskWorkflow,
    WorkflowStatus,
)

log = logging.getLogger(__name__)

TICK_SECONDS = 5
BATCH = 20
MERGED_LOCAL = OUTCOME_OF[FinishingOption.merge_local]
PR_OPENED = OUTCOME_OF[FinishingOption.pull_request]


def _now() -> datetime:
    return datetime.now(UTC)


def _key(project: Project, task: Task) -> str:
    return f"{project.key}-{task.number}"


async def _note(db: AsyncSession, task: Task, reason: str, **data) -> None:
    await engine.record_workflow_event(db, task, None, "auto_start.nothing", {"reason": reason, **data})


async def _in_active_sprint(db: AsyncSession, project: Project | None, task: Task) -> bool:
    """The silent conditions: the project open with the option and sprints on, the task in its active sprint."""
    if (project is None or project.status != ProjectStatus.active or not project.auto_start_next
            or not project.sprints_enabled or task.sprint_id is None):
        return False
    sprint = await db.get(Sprint, task.sprint_id)
    return sprint is not None and sprint.state == SprintState.active


async def _followed_prs(db: AsyncSession, wf: TaskWorkflow, task: Task) -> list[TaskPullRequest]:
    """The pull requests the finish delivered (a production fix has two) when MegooColab follows every one, else []."""
    from app.git import service as git  # local: git imports the workflow

    expected = {PR_MAIN} | ({PR_BACK_MERGE} if wf.back_merge_pr_url else set())
    rows = [r for r in await git.pull_requests_of_task(db, task.id) if r.kind in expected]
    if {r.kind for r in rows} != expected or any(r.connection_id is None for r in rows):
        return []
    return rows


# ---- at the finish ----

async def request(db: AsyncSession, wf: TaskWorkflow, task: Task, *, merged: bool) -> None:
    """Called at the end of finish_workflow. Never raises: a failure is logged and the finish stands."""
    try:
        async with db.begin_nested():
            await _request(db, wf, task, merged=merged)
    except Exception:
        log.exception("auto-start: request failed")


async def _request(db, wf, task, *, merged: bool) -> None:
    if task.in_chat or task.type not in engine.WORKFLOW_TYPES:
        return
    if not await _in_active_sprint(db, await db.get(Project, task.project_id), task):
        return
    if await db.get(AutoStartRequest, task.id) is not None:  # once per task
        return
    rows = await _followed_prs(db, wf, task)
    if merged or wf.finish_outcome == MERGED_LOCAL or (rows and all(r.state == "merged" for r in rows)):
        await _add(db, task, AutoStartState.pending)
    elif wf.finish_outcome == PR_OPENED and rows and not any(r.state == "closed" for r in rows):
        await _add(db, task, AutoStartState.waiting_merge)
        await engine.record_workflow_event(db, task, None, "auto_start.waiting_merge")
    else:  # kept or pushed branch, a connect-only last step, a pull request nobody follows
        await _note(db, task, "not_merged")


async def _add(db, task, state: AutoStartState) -> None:
    await db.execute(insert(AutoStartRequest).values(task_id=task.id, project_id=task.project_id, state=state)
                     .on_conflict_do_nothing(index_elements=["task_id"]))


# ---- a merge seen after the finish ----

async def on_merged(db: AsyncSession, wf: TaskWorkflow, task: Task) -> None:
    """A pull request of a finished workflow turned merged: once every one is, a waiting request is pending.
    Never raises: a failure is logged and the status read stands."""
    try:
        async with db.begin_nested():
            req = (await db.execute(select(AutoStartRequest).where(AutoStartRequest.task_id == task.id)
                                    .with_for_update())).scalar_one_or_none()
            if req is None or req.state != AutoStartState.waiting_merge:
                return
            rows = await _followed_prs(db, wf, task)
            if rows and all(r.state == "merged" for r in rows):
                req.state = AutoStartState.pending
    except Exception:
        log.exception("auto-start: merge check failed")


# ---- the rule, in the API process ----

async def auto_start_loop(stop: asyncio.Event) -> None:
    """Started in the API lifespan beside the trigger loop: the runs it queues go to this process's runners. It waits
    first, so a request is handled about TICK_SECONDS after it becomes pending."""
    while not stop.is_set():
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(stop.wait(), TICK_SECONDS)
        if stop.is_set():
            return
        try:
            await tick()
        except Exception:
            log.exception("auto-start failed")


async def tick() -> None:
    async with SessionLocal() as db:
        ids = (await db.execute(
            select(AutoStartRequest.task_id).where(AutoStartRequest.state == AutoStartState.pending)
            .order_by(AutoStartRequest.created_at).limit(BATCH)
        )).scalars().all()
    for task_id in ids:
        await _handle(task_id)


async def _handle(task_id) -> None:
    """One request, in its own transaction. An unexpected error closes it as failed: it is never retried."""
    try:
        async with SessionLocal() as db:
            req = (await db.execute(
                select(AutoStartRequest).where(AutoStartRequest.task_id == task_id,
                                               AutoStartRequest.state == AutoStartState.pending)
                .with_for_update(skip_locked=True)
            )).scalar_one_or_none()
            if req is None:
                return
            await _run(db, req)
            req.state, req.handled_at = AutoStartState.done, _now()
            await db.commit()
            await engine.dispatch_queued(db)
    except Exception:
        log.exception("auto-start failed")
        async with SessionLocal() as db:
            await db.execute(update(AutoStartRequest).where(
                AutoStartRequest.task_id == task_id, AutoStartRequest.state == AutoStartState.pending,
            ).values(state=AutoStartState.failed, handled_at=_now()))
            await db.commit()


async def _run(db: AsyncSession, req: AutoStartRequest) -> None:
    finished = await db.get(Task, req.task_id)
    project = await db.get(Project, req.project_id)
    if finished is None or not await _in_active_sprint(db, project, finished):
        return  # silent: the option, the sprint or the project changed since the finish
    starter = await db.get(User, project.auto_start_by) if project.auto_start_by else None
    if starter is None or starter.status != UserStatus.active:
        await _note(db, finished, "no_starter")
        return
    # two finishes of one project count one after the other
    await db.execute(text("SELECT pg_advisory_xact_lock(hashtext('auto_start'), hashtext(:p))"),
                     {"p": str(project.id)})
    columns = (await db.execute(select(BoardColumn).where(BoardColumn.project_id == project.id)
                                .order_by(BoardColumn.position))).scalars().all()
    working = [c for c in columns if c.category == ColumnCategory.working]
    todo = [c for c in columns if c.category == ColumnCategory.before][-1]  # a board always keeps one
    if not working:
        await _note(db, finished, "no_column")
        return
    count = await _in_progress(db, [c.id for c in working])
    if count >= project.auto_start_limit:
        await _note(db, finished, "limit", count=count, limit=project.auto_start_limit)
        return
    for candidate in await _candidates(db, finished, todo):
        try:
            async with db.begin_nested():
                started = await _start(db, starter, candidate, finished.sprint_id, todo, working[0])
        except HTTPException as e:  # refused (cannot_use_agent, agent_not_bound, ...): the next card
            await engine.record_workflow_event(db, finished, None, "auto_start.skipped", {
                "key": _key(project, candidate), "reason": str(e.detail), "by": starter.name})
            continue
        if started:
            await engine.record_workflow_event(db, candidate, None, "auto_start.started",
                                               {"after": _key(project, finished)})
            await engine.record_workflow_event(db, finished, None, "auto_start.started_next",
                                               {"key": _key(project, candidate)})
            await task_changed(db, candidate)
            return
    sprint = await db.get(Sprint, finished.sprint_id)
    await _note(db, finished, "none_eligible", sprint=sprint.name)


async def _in_progress(db, working_ids) -> int:
    """Stories, tasks and bugs assigned to an agent in a working column; a person's card does not count."""
    return await db.scalar(select(func.count()).select_from(Task).where(
        Task.column_id.in_(working_ids), on_board(), Task.type.in_(engine.WORKFLOW_TYPES),
        Task.assignee_agent_id.is_not(None)))


async def _candidates(db, finished: Task, todo: BoardColumn) -> list[Task]:
    """The To-do column's cards of the sprint that could start, in board order: a story, task or bug assigned to an
    agent, not blocked by a task outside Done, with no workflow or an idle one."""
    blocker = aliased(Task)
    blocked = (
        select(TaskLink.id)
        .join(blocker, blocker.id == TaskLink.source_id)
        .join(BoardColumn, BoardColumn.id == blocker.column_id)
        .where(TaskLink.target_id == Task.id, TaskLink.kind == LinkKind.blocks,
               BoardColumn.category != ColumnCategory.done)
        .exists()
    )
    rows = await db.execute(
        select(Task).outerjoin(TaskWorkflow, TaskWorkflow.task_id == Task.id)
        .where(Task.column_id == todo.id, Task.sprint_id == finished.sprint_id, on_board(),
               Task.type.in_(engine.WORKFLOW_TYPES), Task.assignee_agent_id.is_not(None),
               (TaskWorkflow.task_id.is_(None)) | (TaskWorkflow.status == WorkflowStatus.idle), ~blocked)
        .order_by(Task.position, Task.number)
    )
    return list(rows.scalars())


async def _start(db, starter: User, task: Task, sprint_id, todo: BoardColumn, working: BoardColumn) -> bool:
    """Starts one card as a person's move into the working column does. False when it changed meanwhile."""
    if not await engine.lock_task_row(db, task.id):
        return False
    await db.refresh(task)
    wf = await engine.lock_workflow(db, task.id)
    if (task.column_id != todo.id or task.sprint_id != sprint_id or task.assignee_agent_id is None
            or task.type not in engine.WORKFLOW_TYPES or (wf is not None and wf.status != WorkflowStatus.idle)):
        return False
    await board.before_move(db, starter, task, working)  # starts the workflow as the starter, or raises
    await engine.move_to_category(db, task, ColumnCategory.working)  # "Moved to In Progress by the workflow"
    return True
