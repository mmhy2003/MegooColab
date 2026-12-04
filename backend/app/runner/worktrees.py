"""Which of a runner's worktrees the server still needs (MC-255)."""

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field
from sqlalchemy import exists, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2a.models import Question, QuestionStatus
from app.agent_runs.models import ACTIVE_STATUSES, AgentRun
from app.agents.models import Agent, AgentBinding
from app.auth.models import User
from app.core.events import Event, publish
from app.git.models import TaskPullRequest
from app.projects.models import BoardColumn, ColumnCategory, Project
from app.tasks.models import Task

# a user event: a worktree of the user's may have been released, so their runners check their worktrees
WORKTREES_RELEASED = "worktrees.released"
MAX_ITEMS = 2000
# a worktree's folder name: a task (PAY-12) or an ask_project question (PAY-Q3)
KEY_RE = re.compile(r"^([A-Z][A-Z0-9]{1,9})-(Q?)([1-9][0-9]{0,8})$")


class WorktreeItem(BaseModel):
    agent_id: str = Field(max_length=100)  # a folder name: not necessarily a UUID
    key: str = Field(max_length=100)


class WorktreeAnswer(BaseModel):
    agent_id: str
    key: str
    state: Literal["needed", "released", "unknown"]
    reason: Literal["done", "pr_merged", "pr_closed", "deleted", "answered", "withdrawn"] | None = None
    released_at: datetime | None = None
    merged_heads: list[str] | None = None


def _uuid(value: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


async def judge(db: AsyncSession, user: User, items: list[WorktreeItem]) -> list[WorktreeAnswer]:
    """One answer per item, in order, from current data only. An existing task or question is judged only when
    the agent ran on it, and a deleted one only when the agent is bound to its project or ran in it: otherwise
    `unknown`, so the answer tells nothing the person couldn't already see."""
    ids = {u for u in (_uuid(i.agent_id) for i in items) if u is not None}
    agents = set(
        (await db.scalars(select(Agent.id).where(Agent.id.in_(ids), Agent.owner_id == user.id))).all()
    ) if ids else set()
    keys = {m.group(1) for m in (KEY_RE.match(i.key) for i in items) if m}
    projects = {
        p.key: p for p in (await db.scalars(select(Project).where(Project.key.in_(keys)))).all()
    } if keys else {}
    answers = []
    for item in items:
        agent_id = _uuid(item.agent_id)
        match = KEY_RE.match(item.key)
        answer = WorktreeAnswer(agent_id=item.agent_id, key=item.key, state="unknown")
        if agent_id in agents and match:
            project = projects.get(match.group(1))
            number = int(match.group(3))
            if project is None:
                answer.state, answer.reason = "released", "deleted"
            elif match.group(2):
                await _question(db, answer, agent_id, project, number)
            else:
                await _task(db, answer, agent_id, project, number)
        answers.append(answer)
    return answers


async def _task(db: AsyncSession, answer: WorktreeAnswer, agent_id: uuid.UUID, project: Project, number: int) -> None:
    task = await db.scalar(select(Task).where(Task.project_id == project.id, Task.number == number))
    if task is None:
        if number < project.next_task_number:
            await _deleted(db, answer, agent_id, project)
        return
    runs = (await db.scalars(select(AgentRun.status).where(AgentRun.task_id == task.id,
                                                           AgentRun.agent_id == agent_id))).all()
    if not runs:
        return
    category = await db.scalar(select(BoardColumn.category).where(BoardColumn.id == task.column_id))
    if category != ColumnCategory.done:
        answer.state = "needed"
        return
    prs = (await db.scalars(select(TaskPullRequest).where(TaskPullRequest.task_id == task.id))).all()
    active = await db.scalar(select(exists().where(AgentRun.task_id == task.id, AgentRun.status.in_(ACTIVE_STATUSES))))
    if active or any(pr.connection_id is not None and pr.state == "open" for pr in prs):
        answer.state = "needed"
        return
    merged = [pr for pr in prs if pr.state == "merged"]
    closed = [pr for pr in prs if pr.state == "closed"]
    answer.state = "released"
    if merged:
        answer.reason = "pr_merged"
    elif any(pr.connection_id is not None for pr in closed):
        answer.reason = "pr_closed"
    else:
        answer.reason = "done"
    times = [task.completed_at or task.updated_at]
    times += [pr.merged_at for pr in merged if pr.merged_at is not None] + [pr.updated_at for pr in closed]
    answer.released_at = max(times)
    answer.merged_heads = [pr.head_sha for pr in merged if pr.connection_id is not None and pr.head_sha] or None


async def _question(
    db: AsyncSession, answer: WorktreeAnswer, agent_id: uuid.UUID, project: Project, number: int
) -> None:
    q = await db.scalar(select(Question).where(Question.target_project_id == project.id, Question.number == number))
    if q is None:
        if number < project.next_question_number:
            await _deleted(db, answer, agent_id, project)
        return
    if not await db.scalar(select(exists().where(AgentRun.question_id == q.id, AgentRun.agent_id == agent_id))):
        return
    if q.status == QuestionStatus.answered:
        answer.state, answer.reason, answer.released_at = "released", "answered", q.answered_at
    elif q.status == QuestionStatus.withdrawn:
        answer.state, answer.reason, answer.released_at = "released", "withdrawn", q.updated_at
    else:
        answer.state = "needed"


async def _deleted(db: AsyncSession, answer: WorktreeAnswer, agent_id: uuid.UUID, project: Project) -> None:
    """A task or question below the counter that no longer exists: released when the agent is bound to the
    project or ran on one of its tasks or questions."""
    known = await db.scalar(select(
        exists().where(AgentBinding.agent_id == agent_id, AgentBinding.project_id == project.id)
        | exists().where(
            AgentRun.agent_id == agent_id,
            or_(AgentRun.task_id.in_(select(Task.id).where(Task.project_id == project.id)),
                AgentRun.question_id.in_(select(Question.id).where(Question.target_project_id == project.id))),
        )
    ))
    if known:
        answer.state, answer.reason = "released", "deleted"


async def released(db: AsyncSession, *, task_ids=(), question_ids=()) -> None:
    """One `worktrees.released` event per owner of an agent with a run on these tasks or questions (lists or selects
    of ids). Inside the caller's transaction, so it is delivered only if that commits; call it before a delete."""
    where = [AgentRun.task_id.in_(task_ids)] if _given(task_ids) else []
    where += [AgentRun.question_id.in_(question_ids)] if _given(question_ids) else []
    if not where:
        return
    owners = await db.scalars(
        select(Agent.owner_id).distinct().join(AgentRun, AgentRun.agent_id == Agent.id).where(or_(*where))
    )
    for owner in owners.all():
        await publish(db, Event(type=WORKTREES_RELEASED, user_id=owner))


def _given(ids) -> bool:
    """A select always counts; a list or tuple only when it isn't empty."""
    return not isinstance(ids, list | tuple) or len(ids) > 0
