"""Auto-start (MC-307): when a sprint task's workflow finishes and its work is merged, the first eligible card of the
To-do column (the last `before` column) of the same active sprint moves to the first working column and its agent
starts, on behalf of the person who turned the project option on (`Project.auto_start_by`).

The finish only records a request (`request`), in a savepoint, so it can never undo the finish; a pull request seen
merged after the finish turns a waiting request pending (`on_merged`). The API process runs the rule
(`auto_start_loop`), where the runner connections live: each request once, in a transaction of its own."""

import logging
from datetime import UTC, datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.git.models import PR_BACK_MERGE, PR_MAIN, TaskPullRequest
from app.projects.models import Project, ProjectStatus
from app.sprints.models import Sprint, SprintState
from app.tasks.models import Task
from app.workflow import engine
from app.workflow.finish import OUTCOME_OF
from app.workflow.models import (
    AutoStartRequest,
    AutoStartState,
    FinishingOption,
    TaskWorkflow,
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
