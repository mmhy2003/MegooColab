import re
import uuid
from collections import defaultdict
from contextvars import ContextVar
from datetime import UTC, datetime

from fastapi import HTTPException, status
from sqlalchemy import delete, func, insert, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.models import Agent
from app.agents.service import agent_statuses, can_use_agent, is_usable_binding, runner_info
from app.auth.models import Role, User, UserStatus
from app.core.events import Event, publish
from app.notifications import service as notifications
from app.notifications.models import Kind
from app.projects.access import can_manage_project, get_project_for
from app.projects.models import BoardColumn, ColumnCategory, Label, Project, ProjectTeam
from app.projects.schemas import LabelOut
from app.runner import worktrees
from app.sprints.service import snapshot_if_active
from app.tasks import ordering
from app.tasks.branches import branch_from_locked, valid_branch_name
from app.tasks.models import (
    LinkKind,
    Task,
    TaskEvent,
    TaskLink,
    TaskType,
    task_labels,
    task_watchers,
)
from app.tasks.schemas import (
    AssigneeAgentOut,
    LinkedTask,
    MoveIn,
    TaskCreate,
    TaskLinkOut,
    TaskOut,
    TaskUpdate,
)
from app.tasks.visibility import on_board
from app.teams.models import TeamMember
from app.teams.service import user_team_ids
from app.triggers import emit as trigger_emit
from app.workflow.models import DocKind, DocStatus, TaskWorkflow, WorkflowDocument
from app.workflow.rules import can_act
from app.workflow.schemas import PullRequestOut, TaskWorkflowOut

# the chat a change came from, while a chat's agent changes the board: {"id", "title"}. The changed task's events
# carry it, so its history links back to the conversation.
event_origin: ContextVar[dict[str, str] | None] = ContextVar("event_origin", default=None)

KEY_RE = re.compile(r"^([A-Za-z][A-Za-z0-9]{1,9})-(\d+)$")
POSITION_STEP = 1024.0


def _now() -> datetime:
    return datetime.now(UTC)


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND, "task_not_found")


async def get_task_for(
    db: AsyncSession, user: User, key: str, write: bool = False
) -> tuple[Task, Project]:
    m = KEY_RE.match(key)
    if not m:
        raise _not_found()
    project = await get_project_for(db, user, m.group(1), write=write)
    task = (
        await db.execute(
            select(Task).where(Task.project_id == project.id, Task.number == int(m.group(2)))
        )
    ).scalar_one_or_none()
    if task is None:
        raise _not_found()
    if task.in_chat:  # a chat round: only the people who see the chat see it
        from app.chats.models import Chat  # local: the chats modules import this one
        from app.chats.service import can_see_chat

        chat = await db.get(Chat, task.chat_id) if task.chat_id else None
        if chat is None or not await can_see_chat(db, user, chat):
            raise _not_found()
    return task, project


async def task_changed(db: AsyncSession, task: Task, kind: str = "task.updated") -> None:
    """Tells live boards about a task change (and keeps an active sprint's burndown current)."""
    await publish(db, Event(type=kind, project_id=task.project_id, task_id=task.id))
    if kind != "task.deleted":
        await snapshot_if_active(db, task.sprint_id)


async def _waiting_on(db: AsyncSession, task_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
    from app.a2a.models import OPEN_STATUSES, Question  # local: a2a imports this module

    out: dict[uuid.UUID, list[str]] = defaultdict(list)
    rows = await db.execute(
        select(Question.from_task_id, Project.key)
        .join(Project, Project.id == Question.target_project_id)
        .where(Question.from_task_id.in_(task_ids), Question.status.in_(OPEN_STATUSES))
        .distinct()
        .order_by(Project.key)
    )
    for task_id, key in rows:
        out[task_id].append(key)
    return out


async def pull_requests_of(
    db: AsyncSession, task_ids: list[uuid.UUID], kind: str = "main"
) -> dict[uuid.UUID, PullRequestOut]:
    """The tasks' pull requests of one kind: "main" (their own) or "back_merge" (a production fix's second)."""
    from app.git.models import GitConnection, TaskPullRequest  # local: git imports the task models

    rows = await db.execute(
        select(TaskPullRequest, GitConnection.kind)
        .outerjoin(GitConnection, GitConnection.id == TaskPullRequest.connection_id)
        .where(TaskPullRequest.task_id.in_(task_ids), TaskPullRequest.kind == kind)
    )
    return {
        r.task_id: PullRequestOut(
            url=r.url, state=r.state, checks=r.checks, review=r.review, tracked=r.connection_id is not None,
            error=None if r.error == "branch_mismatch" else r.error, limited=r.limited, host=host,
            next_check_at=r.next_check_at)
        for r, host in rows.all()
    }


async def tasks_out(db: AsyncSession, tasks: list[Task], viewer: User) -> list[TaskOut]:
    if not tasks:
        return []
    ids = [t.id for t in tasks]
    project_keys = dict(
        (await db.execute(select(Project.id, Project.key).where(Project.id.in_({t.project_id for t in tasks})))).all()
    )
    categories = dict(
        (await db.execute(select(BoardColumn.id, BoardColumn.category).where(BoardColumn.id.in_({t.column_id for t in tasks})))).all()
    )
    labels: dict[uuid.UUID, list[LabelOut]] = defaultdict(list)
    for task_id, label in await db.execute(
        select(task_labels.c.task_id, Label)
        .join(Label, Label.id == task_labels.c.label_id)
        .where(task_labels.c.task_id.in_(ids))
        .order_by(Label.name)
    ):
        labels[task_id].append(LabelOut.model_validate(label))
    sub_counts: dict[uuid.UUID, tuple[int, int]] = {}
    child = select(
        Task.parent_id,
        func.count(),
        func.count().filter(BoardColumn.category == ColumnCategory.done),
    ).join(BoardColumn, BoardColumn.id == Task.column_id).where(
        Task.parent_id.in_(ids), Task.type == TaskType.subtask
    ).group_by(Task.parent_id)
    for parent_id, total, done in await db.execute(child):
        sub_counts[parent_id] = (total, done)
    watchers: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
    for task_id, user_id in await db.execute(
        select(task_watchers.c.task_id, task_watchers.c.user_id).where(task_watchers.c.task_id.in_(ids))
    ):
        watchers[task_id].append(user_id)
    links = await _links_for(db, ids)
    workflows = await _workflows_for(db, tasks, viewer)
    waiting = await _waiting_on(db, ids)
    pulls = await pull_requests_of(db, ids)
    back_merges = await pull_requests_of(db, ids, "back_merge")
    agent_ids = {t.assignee_agent_id for t in tasks if t.assignee_agent_id}
    agents: dict[uuid.UUID, AssigneeAgentOut] = {}
    if agent_ids:
        rows = list((await db.execute(select(Agent).where(Agent.id.in_(agent_ids)))).scalars())
        statuses = await agent_statuses(db, [a.id for a in rows], {a.id: a.max_concurrent_runs for a in rows})
        for a in rows:
            agents[a.id] = AssigneeAgentOut(
                id=a.id, name=a.name, program=a.program, owner_id=a.owner_id, status=statuses[a.id],
                runner=runner_info(a.id),
            )
    return [
        TaskOut(
            chat_id=t.chat_id if t.in_chat else None,
            id=t.id,
            key=f"{project_keys[t.project_id]}-{t.number}",
            number=t.number,
            project_id=t.project_id,
            type=t.type,
            title=t.title,
            description_md=t.description_md,
            column_id=t.column_id,
            column_category=categories[t.column_id],
            position=t.position,
            priority=t.priority,
            story_points=t.story_points,
            due_date=t.due_date,
            assignee_user_id=t.assignee_user_id,
            assignee_agent_id=t.assignee_agent_id,
            assignee_agent=agents.get(t.assignee_agent_id) if t.assignee_agent_id else None,
            reporter_id=t.reporter_id,
            parent_id=t.parent_id,
            sprint_id=t.sprint_id,
            completed_at=t.completed_at,
            created_at=t.created_at,
            updated_at=t.updated_at,
            labels=labels.get(t.id, []),
            subtask_count=sub_counts.get(t.id, (0, 0))[0],
            subtask_done_count=sub_counts.get(t.id, (0, 0))[1],
            links=links.get(t.id, []),
            watcher_ids=watchers.get(t.id, []),
            workflow=workflows.get(t.id),
            waiting_on=waiting.get(t.id, []),
            pull_request=pulls.get(t.id),
            back_merge_pull_request=back_merges.get(t.id),
            branch_from=t.branch_from,
            start_branch=t.start_branch,
            back_merge_into=t.back_merge_into,
            branch_from_locked=t.start_branch is not None or (
                (wf := workflows.get(t.id)) is not None and wf.driver == "connect_only" and wf.status != "idle"
            ),
        )
        for t in tasks
    ]


async def _workflows_for(
    db: AsyncSession, tasks: list[Task], viewer: User
) -> dict[uuid.UUID, TaskWorkflowOut]:
    """One query for every task workflow; steps_total is the step count of the latest approved plan.
    can_act is the engine's WF-6 rule for the viewer, evaluated in bulk."""
    ids = [t.id for t in tasks]
    plan_steps = (
        select(func.jsonb_array_length(WorkflowDocument.steps))
        .where(
            WorkflowDocument.task_id == TaskWorkflow.task_id,
            WorkflowDocument.kind == DocKind.plan,
            WorkflowDocument.status == DocStatus.approved,
        )
        .order_by(WorkflowDocument.version.desc())
        .limit(1)
        .scalar_subquery()
    )
    rows = list(await db.execute(select(TaskWorkflow, plan_steps).where(TaskWorkflow.task_id.in_(ids))))
    by_task = {t.id: t for t in tasks}
    owners: dict[uuid.UUID, uuid.UUID] = {}
    manages: dict[uuid.UUID, bool] = {}
    if rows:
        agent_ids = {by_task[wf.task_id].assignee_agent_id or wf.agent_id for wf, _ in rows} - {None}
        if agent_ids:
            owners = dict((await db.execute(select(Agent.id, Agent.owner_id).where(Agent.id.in_(agent_ids)))).all())
        my_teams = await user_team_ids(db, viewer.id)
        project_teams: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
        for project_id, team_id in await db.execute(
            select(ProjectTeam.project_id, ProjectTeam.team_id).where(
                ProjectTeam.project_id.in_({t.project_id for t in tasks})
            )
        ):
            project_teams[project_id].add(team_id)
        for project_id in {t.project_id for t in tasks}:
            manages[project_id] = can_manage_project(viewer, project_teams[project_id], my_teams)

    def viewer_can_act(wf: TaskWorkflow) -> bool:
        task = by_task[wf.task_id]
        return can_act(
            viewer, task, wf, manages.get(task.project_id, False), owners.get(task.assignee_agent_id or wf.agent_id)
        )

    return {
        wf.task_id: TaskWorkflowOut(
            driver=wf.driver,
            stage=wf.stage,
            status=wf.status,
            needs=wf.needs,
            enforcement=wf.enforcement,
            current_step=wf.current_step,
            steps_total=total,
            escalation_reason=wf.escalation_reason,
            can_act=viewer_can_act(wf),
        )
        for wf, total in rows
    }


async def _links_for(db: AsyncSession, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[TaskLinkOut]]:
    rows = list(
        (await db.execute(
            select(TaskLink).where((TaskLink.source_id.in_(ids)) | (TaskLink.target_id.in_(ids)))
        )).scalars()
    )
    if not rows:
        return {}
    other_ids = {r.source_id for r in rows} | {r.target_id for r in rows}
    info = {
        tid: LinkedTask(key=f"{pkey}-{num}", title=title, column_category=cat)
        for tid, pkey, num, title, cat in await db.execute(
            select(Task.id, Project.key, Task.number, Task.title, BoardColumn.category)
            .join(Project, Project.id == Task.project_id)
            .join(BoardColumn, BoardColumn.id == Task.column_id)
            .where(Task.id.in_(other_ids))
        )
    }
    out: dict[uuid.UUID, list[TaskLinkOut]] = defaultdict(list)
    wanted = set(ids)
    for r in rows:
        if r.source_id in wanted:
            out[r.source_id].append(TaskLinkOut(id=r.id, kind=str(r.kind), task=info[r.target_id]))
        if r.target_id in wanted:
            kind = "blocked_by" if r.kind == LinkKind.blocks else "relates"
            out[r.target_id].append(TaskLinkOut(id=r.id, kind=kind, task=info[r.source_id]))
    return out


async def task_out(db: AsyncSession, task: Task, viewer: User) -> TaskOut:
    await db.flush()
    await db.refresh(task)
    return (await tasks_out(db, [task], viewer))[0]


async def record_event(
    db: AsyncSession, task: Task, actor_id: uuid.UUID | None, kind: str, data: dict | None = None
) -> TaskEvent:
    data = dict(data or {})
    origin = event_origin.get()
    if origin is not None and not task.in_chat:
        data.setdefault("chat", origin)
    event = TaskEvent(task_id=task.id, actor_user_id=actor_id, kind=kind, data=data)
    db.add(event)
    if actor_id is not None:  # a person acted on the task: what they were told about it is dealt with
        await notifications.read_by_acting(db, actor_id, task_id=task.id)
    return event


async def get_column(db: AsyncSession, project: Project, column_id: uuid.UUID) -> BoardColumn:
    col = await db.get(BoardColumn, column_id)
    if col is None or col.project_id != project.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_column")
    return col


async def first_before_column(db: AsyncSession, project: Project) -> BoardColumn:
    return (
        await db.execute(
            select(BoardColumn)
            .where(BoardColumn.project_id == project.id, BoardColumn.category == ColumnCategory.before)
            .order_by(BoardColumn.position)
            .limit(1)
        )
    ).scalar_one()


async def end_position(db: AsyncSession, column_id: uuid.UUID) -> float:
    current = (
        await db.execute(select(func.max(Task.position)).where(Task.column_id == column_id))
    ).scalar_one()
    return (current or 0.0) + POSITION_STEP


def apply_column(task: Task, column: BoardColumn) -> None:
    """Moves the task into the column and keeps completed_at in step with 'done'."""
    task.column_id = column.id
    if column.category == ColumnCategory.done:
        task.completed_at = task.completed_at or _now()
    else:
        task.completed_at = None


async def validate_parent(
    db: AsyncSession,
    project: Project,
    task_type: TaskType,
    parent_id: uuid.UUID | None,
    task_id: uuid.UUID | None = None,
) -> None:
    def invalid() -> HTTPException:
        return HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_parent")

    if (task_type == TaskType.epic and parent_id is not None) or (task_type == TaskType.subtask and parent_id is None):
        raise invalid()
    if parent_id is None:
        return
    parent = await db.get(Task, parent_id)
    if parent is None or parent.project_id != project.id or parent.id == task_id:
        raise invalid()
    if task_type == TaskType.subtask and parent.type in (TaskType.epic, TaskType.subtask):
        raise invalid()
    if task_type in (TaskType.story, TaskType.task, TaskType.bug) and parent.type != TaskType.epic:
        raise invalid()


async def validate_children_after_type_change(db: AsyncSession, task: Task, new_type: TaskType) -> None:
    child_types = set(
        (await db.execute(select(Task.type).where(Task.parent_id == task.id))).scalars()
    )
    if not child_types:
        return
    allowed = {
        TaskType.epic: {TaskType.story, TaskType.task, TaskType.bug},
        TaskType.subtask: set(),
    }.get(new_type, {TaskType.subtask})
    if not child_types <= allowed:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_parent")


async def check_assignee(db: AsyncSession, project: Project, user_id: uuid.UUID | None) -> None:
    if user_id is None:
        return
    user = await db.get(User, user_id)
    ok = False
    if user is not None and user.status != UserStatus.deactivated:
        if user.role == Role.admin:
            ok = True
        else:
            ok = (
                await db.execute(
                    select(ProjectTeam.project_id)
                    .join(TeamMember, TeamMember.team_id == ProjectTeam.team_id)
                    .where(ProjectTeam.project_id == project.id, TeamMember.user_id == user_id)
                    .limit(1)
                )
            ).first() is not None
    if not ok:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "assignee_no_access")


async def check_agent_assignee(
    db: AsyncSession, user: User, project: Project, agent_id: uuid.UUID | None
) -> None:
    """Order matters: unknown agent 422, not bound to the project 422, not allowed to use it 403."""
    if agent_id is None:
        return
    agent = await db.get(Agent, agent_id)
    if agent is None:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "unknown_agent")
    if not await is_usable_binding(db, agent_id, project.id):  # also when its owner lost access
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "agent_not_bound")
    if not await can_use_agent(db, user, agent, project):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "cannot_use_agent")


async def set_labels(db: AsyncSession, project: Project, task: Task, label_ids: list[uuid.UUID]) -> None:
    wanted = set(label_ids)
    if wanted:
        found = set(
            (await db.execute(select(Label.id).where(Label.id.in_(wanted), Label.project_id == project.id))).scalars()
        )
        if found != wanted:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_label")
    await db.execute(delete(task_labels).where(task_labels.c.task_id == task.id))
    if wanted:
        await db.execute(insert(task_labels), [{"task_id": task.id, "label_id": lid} for lid in wanted])


async def add_watcher(db: AsyncSession, task_id: uuid.UUID, user_id: uuid.UUID) -> None:
    exists = (
        await db.execute(
            select(task_watchers).where(task_watchers.c.task_id == task_id, task_watchers.c.user_id == user_id)
        )
    ).first()
    if not exists:
        await db.execute(insert(task_watchers).values(task_id=task_id, user_id=user_id))


async def next_number(db: AsyncSession, project: Project) -> int:
    # the row lock taken by UPDATE serializes concurrent creates in the same project
    return (
        await db.execute(
            update(Project)
            .where(Project.id == project.id)
            .values(next_task_number=Project.next_task_number + 1)
            .returning(Project.next_task_number - 1)
        )
    ).scalar_one()


async def create_task(
    db: AsyncSession, user: User, project: Project, data: TaskCreate,
    *, chat_id: uuid.UUID | None = None, chat_round: int | None = None,
) -> Task:
    """`chat_id`: a round of that agent chat, kept off the board (in_chat) and announced to nobody."""
    await validate_parent(db, project, data.type, data.parent_id)
    branch_from = clean_branch_from(data.branch_from)
    if data.assignee_user_id and data.assignee_agent_id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "single_assignee")
    await check_assignee(db, project, data.assignee_user_id)
    await check_agent_assignee(db, user, project, data.assignee_agent_id)
    column = (
        await get_column(db, project, data.column_id) if data.column_id else await first_before_column(db, project)
    )
    task = Task(
        project_id=project.id,
        number=await next_number(db, project),
        type=data.type,
        title=data.title,
        description_md=data.description_md,
        position=await end_position(db, column.id),
        priority=data.priority,
        story_points=data.story_points,
        due_date=data.due_date,
        assignee_user_id=data.assignee_user_id,
        assignee_agent_id=data.assignee_agent_id,
        reporter_id=user.id,
        parent_id=data.parent_id,
        branch_from=branch_from,
        chat_id=chat_id,
        chat_round=chat_round,
        in_chat=chat_id is not None,
    )
    apply_column(task, column)
    db.add(task)
    await db.flush()
    if data.label_ids:
        await set_labels(db, project, task, data.label_ids)
    await add_watcher(db, task.id, user.id)
    await record_event(db, task, user.id, "created", {"column": str(column.id)})
    if not task.in_chat:  # the chat itself is what the people concerned follow
        await trigger_emit.task_created(db, task, user)
        await notify_assigned(db, user, project, task)
    # local: memory imports the task modules
    from app.memory.sources import queue_extract

    await queue_extract(db, "task", task.id)
    return task


async def notify_assigned(db: AsyncSession, actor: User, project: Project, task: Task) -> None:
    """The new assignee hears about it; for an agent, its owner (NOT-1)."""
    key = f"{project.key}-{task.number}"
    if task.assignee_user_id is not None:
        recipient, title = task.assignee_user_id, f"{actor.name} assigned you {key}"
    elif task.assignee_agent_id is not None:
        agent = await db.get(Agent, task.assignee_agent_id)
        recipient, title = agent.owner_id, f"{actor.name} assigned {key} to {agent.name}"
    else:
        return
    await notifications.notify(db, [recipient], Kind.assigned, title=title, body=task.title,
                               link=f"/projects/{project.key}/board?task={key}", task_id=task.id,
                               project_id=project.id, actor_id=actor.id)


async def notify_done(db: AsyncSession, task: Task, *, actor: User | None = None, agent: Agent | None = None) -> None:
    """The task moved into Done (from a column that isn't): its assignee (for an agent, the agent's owner) hears it as
    task_done, everyone else on the project's teams as team_task_done; never the person who moved it. A subtask tells
    nobody: its parent task stands for it. Moved by `actor` (a person), by `agent` (a chat's agent, with its owner's
    rights), or, with neither, by its workflow."""
    if task.in_chat:  # a chat's round: the chat itself is what the people concerned follow
        return
    if task.type == TaskType.subtask:  # a plan step or a hand-made subtask: only its parent's Done is news
        return
    project = await db.get(Project, task.project_id)
    key = f"{project.key}-{task.number}"
    if actor is not None:
        by = f"by {actor.name}"
    elif agent is not None:
        by = f"by {agent.name}"
    else:
        by = "when its workflow finished"
    mine: set[uuid.UUID] = set()
    if task.assignee_user_id is not None:
        mine.add(task.assignee_user_id)
    elif task.assignee_agent_id is not None:
        owner = await db.scalar(select(Agent.owner_id).where(Agent.id == task.assignee_agent_id))
        if owner is not None:
            mine.add(owner)
    team = set((await db.execute(
        select(TeamMember.user_id).join(ProjectTeam, ProjectTeam.team_id == TeamMember.team_id)
        .where(ProjectTeam.project_id == project.id)
    )).scalars()) - mine
    mover_owner = agent.owner_id if agent is not None else None
    for kind, people in ((Kind.task_done, mine), (Kind.team_task_done, team)):
        for told, body in (
            ([u for u in people if u != mover_owner], f"{task.title} — moved to Done {by}"),
            ([u for u in people if u == mover_owner], f"{task.title} — moved to Done {by} (your agent)"),
        ):
            await notifications.notify(db, told, kind, title=f"{key} is done", body=body,
                                       link=f"/projects/{project.key}/board?task={key}", task_id=task.id,
                                       project_id=project.id, actor_id=actor.id if actor is not None else None)


TRACKED_FIELDS = (
    "type", "parent_id", "title", "description_md", "priority", "story_points", "due_date", "branch_from",
)


def clean_branch_from(value: str | None) -> str | None:
    """Branch from as stored: stripped, empty means none, otherwise a valid branch name (422)."""
    value = (value or "").strip()
    if not value:
        return None
    if not valid_branch_name(value):
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_branch_name")
    return value


def _jsonable(v):
    if v is None or isinstance(v, (int, float, str, bool)):
        return v
    return str(v)


async def update_task(db: AsyncSession, user: User, project: Project, task: Task, data: TaskUpdate) -> Task:
    fields = data.model_fields_set
    before = {name: getattr(task, name) for name in TRACKED_FIELDS}
    if "branch_from" in fields:
        branch_from = clean_branch_from(data.branch_from)
        if branch_from != task.branch_from:
            if await branch_from_locked(db, task):
                raise HTTPException(status.HTTP_409_CONFLICT, "branch_from_locked")
            task.branch_from = branch_from
    new_type = data.type if "type" in fields and data.type is not None else task.type
    new_parent = data.parent_id if "parent_id" in fields else task.parent_id
    if "type" in fields or "parent_id" in fields:
        await validate_parent(db, project, new_type, new_parent, task_id=task.id)
        if new_type != task.type:
            # imported here: the workflow engine imports this module
            from app.workflow import board

            await board.before_type_change(db, task, new_type)
            await validate_children_after_type_change(db, task, new_type)
        task.type, task.parent_id = new_type, new_parent
    if "assignee_user_id" in fields or "assignee_agent_id" in fields:
        new_user, new_agent = task.assignee_user_id, task.assignee_agent_id
        if "assignee_user_id" in fields:
            new_user = data.assignee_user_id
            new_agent = None if new_user else new_agent
        if "assignee_agent_id" in fields:
            if new_user and data.assignee_agent_id and "assignee_user_id" in fields:
                raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "single_assignee")
            new_agent = data.assignee_agent_id
            new_user = None if new_agent else new_user
        if (new_user, new_agent) != (task.assignee_user_id, task.assignee_agent_id):
            # imported here: the workflow engine imports this module
            from app.workflow import board

            await board.before_reassign(db, task, new_agent, new_user)
            if new_user != task.assignee_user_id:
                await check_assignee(db, project, new_user)
            if new_agent != task.assignee_agent_id:
                await check_agent_assignee(db, user, project, new_agent)
            await record_event(db, task, user.id, "assigned", {
                "from": _jsonable(task.assignee_user_id), "to": _jsonable(new_user),
                "to_agent": _jsonable(new_agent)})
            task.assignee_user_id, task.assignee_agent_id = new_user, new_agent
            await notify_assigned(db, user, project, task)
    for name in ("title", "description_md", "priority"):
        if name in fields and getattr(data, name) is not None:
            setattr(task, name, getattr(data, name))
    for name in ("story_points", "due_date"):
        if name in fields:
            setattr(task, name, getattr(data, name))
    if "label_ids" in fields and data.label_ids is not None:
        await set_labels(db, project, task, data.label_ids)
        await record_event(db, task, user.id, "field_changed", {"field": "labels"})
    for name, old in before.items():
        new = getattr(task, name)
        if new != old:
            change = {"field": name}
            if name != "description_md":
                change |= {"from": _jsonable(old), "to": _jsonable(new)}
            await record_event(db, task, user.id, "field_changed", change)
    if before["title"] != task.title or before["description_md"] != task.description_md:
        # local: memory imports the task modules
        from app.memory.sources import queue_extract

        await queue_extract(db, "task", task.id)
    task.updated_at = _now()
    return task


def deleted_with(task: Task):
    """Select of the ids delete_task removes: the task and, unless it is an epic (whose children are
    detached), the subtasks the parent_id cascade takes with it."""
    if task.type == TaskType.epic:
        return select(Task.id).where(Task.id == task.id)
    tree = select(Task.id).where(Task.id == task.id).cte("deleted_tree", recursive=True)
    tree = tree.union_all(select(Task.id).where(Task.parent_id == tree.c.id))
    return select(tree.c.id)


async def delete_task(db: AsyncSession, task: Task) -> None:
    if task.type == TaskType.epic:
        await db.execute(update(Task).where(Task.parent_id == task.id).values(parent_id=None))
    await db.delete(task)
    # local: memory imports the task modules
    from app.memory.sources import queue_forget

    await queue_forget(db)


async def list_tasks(
    db: AsyncSession,
    project: Project,
    *,
    type_: TaskType | None = None,
    assignee: str | None = None,
    label: uuid.UUID | None = None,
    epic: uuid.UUID | None = None,
    sprint: str | None = None,
    column: uuid.UUID | None = None,
    q: str | None = None,
) -> list[Task]:
    stmt = select(Task).where(Task.project_id == project.id, on_board()).order_by(Task.position, Task.number)
    if type_:
        stmt = stmt.where(Task.type == type_)
    if assignee:
        is_agent = assignee.startswith("agent:")
        try:
            who = uuid.UUID(assignee.removeprefix("agent:"))
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_assignee")
        stmt = stmt.where((Task.assignee_agent_id if is_agent else Task.assignee_user_id) == who)
    if label:
        stmt = stmt.where(Task.id.in_(select(task_labels.c.task_id).where(task_labels.c.label_id == label)))
    if epic:
        stmt = stmt.where(Task.parent_id == epic)
    if column:
        stmt = stmt.where(Task.column_id == column)
    if q:
        stmt = stmt.where(Task.title.ilike(f"%{q}%"))
    if sprint == "backlog":
        stmt = stmt.where(Task.sprint_id.is_(None))
    elif sprint == "active":
        from app.sprints.models import Sprint, SprintState

        stmt = stmt.where(
            Task.sprint_id.in_(
                select(Sprint.id).where(Sprint.project_id == project.id, Sprint.state == SprintState.active)
            )
        )
    elif sprint:
        try:
            stmt = stmt.where(Task.sprint_id == uuid.UUID(sprint))
        except ValueError:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_sprint")
    return list((await db.execute(stmt)).scalars())



async def _column_tasks(db: AsyncSession, column_id: uuid.UUID, exclude: uuid.UUID) -> list[Task]:
    rows = await db.execute(
        select(Task).where(Task.column_id == column_id, Task.id != exclude, on_board()).order_by(Task.position, Task.number)
    )
    return list(rows.scalars())


async def move_task(db: AsyncSession, user: User, project: Project, task: Task, data: MoveIn) -> Task:
    """Drops the task into `column_id` below `before_key` and above `after_key`."""
    column = await get_column(db, project, data.column_id)
    siblings = await _column_tasks(db, column.id, exclude=task.id)
    by_key = {f"{project.key}-{t.number}": i for i, t in enumerate(siblings)}

    def index_of(key: str | None) -> int | None:
        if key is None:
            return None
        i = by_key.get(key.upper())
        if i is None:
            raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_neighbor")
        return i

    bi, ai = index_of(data.before_key), index_of(data.after_key)
    # one neighbour is enough: the other is whatever card is adjacent to it
    if bi is not None and ai is None:
        ai = bi + 1 if bi + 1 < len(siblings) else None
    elif ai is not None and bi is None:
        bi = ai - 1 if ai > 0 else None
    elif bi is None and ai is None:
        bi = len(siblings) - 1 if siblings else None  # no neighbours given: append
    if bi is not None and ai is not None and ai != bi + 1:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "invalid_neighbor")

    def pos(i: int | None) -> float | None:
        return siblings[i].position if i is not None else None

    new_pos = ordering.position_between(pos(bi), pos(ai))
    if bi is not None and ai is not None and (
        ordering.needs_rebalance(pos(bi), new_pos) or ordering.needs_rebalance(new_pos, pos(ai))
    ):
        # gap exhausted: renumber the column, then split the fresh gap
        for n, t in enumerate(siblings, start=1):
            t.position = n * ordering.STEP
        await db.flush()
        new_pos = ordering.position_between(pos(bi), pos(ai))
    # imported here: the workflow engine imports this module
    from app.workflow import board

    await board.before_move(db, user, task, column)  # may refuse, or start, resume or pause the workflow
    task.position = new_pos
    if column.id != task.column_id:
        await record_event(db, task, user.id, "status_changed", {
            "from_column": str(task.column_id), "to_column": str(column.id), "to_category": str(column.category)})
    was_done = await db.scalar(select(BoardColumn.category).where(BoardColumn.id == task.column_id)) == ColumnCategory.done
    old_column_id = task.column_id
    apply_column(task, column)
    task.updated_at = _now()
    if column.id != old_column_id:
        await trigger_emit.task_moved(db, task, old_column_id, column, user)
    if column.category == ColumnCategory.done and not was_done:
        await worktrees.released(db, task_ids=[task.id])
        from app.mcp_server.auth import current_run  # local: the MCP tools import this module

        run = current_run.get()  # a chat's agent, acting with its owner's rights
        if run is not None:
            await notify_done(db, task, agent=await db.get(Agent, run.agent_id))
        else:
            await notify_done(db, task, actor=user)
    return task


async def add_link(db: AsyncSession, user: User, project: Project, task: Task, target_key: str, kind: LinkKind) -> TaskLink:
    target, _ = await get_task_for(db, user, target_key)
    if target.id == task.id:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cannot_link_to_self")
    if target.project_id != task.project_id:
        # cross-project links would show the other task's title to people without access to it
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "cross_project_link")
    exists = (
        await db.execute(
            select(TaskLink.id).where(
                TaskLink.kind == kind,
                ((TaskLink.source_id == task.id) & (TaskLink.target_id == target.id))
                | ((TaskLink.source_id == target.id) & (TaskLink.target_id == task.id) & (kind == LinkKind.relates)),
            )
        )
    ).first()
    if exists:
        raise HTTPException(status.HTTP_409_CONFLICT, "link_exists")
    link = TaskLink(source_id=task.id, target_id=target.id, kind=kind)
    db.add(link)
    await db.flush()
    return link


async def remove_watcher(db: AsyncSession, task_id: uuid.UUID, user_id: uuid.UUID) -> None:
    await db.execute(
        delete(task_watchers).where(task_watchers.c.task_id == task_id, task_watchers.c.user_id == user_id)
    )
