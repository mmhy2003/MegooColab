# MC-307 plan: auto-start the next sprint task when one finishes

## Goal
With the project option on, a sprint task whose workflow finishes with merged work makes the next eligible To-do card of the same active sprint move to In progress, and its agent starts. With the option off, nothing changes.

## Architecture
A new module `backend/app/workflow/auto_start.py` holds the whole rule. `finish_workflow` calls `auto_start.request` (inside a savepoint), which writes one `auto_start_requests` row (`pending` or `waiting_merge`) or leaves a note. `git/service.apply_status` calls `auto_start.on_merged` when a finished task's pull request turns merged. `auto_start_loop`, started in the API lifespan beside `trigger_loop`, runs `tick()` every 5 seconds: each pending request in its own transaction, then `engine.dispatch_queued`.

## File map
| File | Change |
|---|---|
| `backend/app/projects/models.py` | `Project.auto_start_next`, `auto_start_limit` (check 1–10), `auto_start_by` |
| `backend/app/workflow/models.py` | `AutoStartState`, `AutoStartRequest` (table `auto_start_requests`) |
| `backend/migrations/versions/<rev>_auto_start.py` | new migration (generated, plus a hand-added check constraint) |
| `backend/app/projects/schemas.py`, `service.py`, `router.py` | PATCH fields, `ProjectOut` fields, starter on off→on, audit |
| `backend/app/workflow/auto_start.py` | new: `request`, `on_merged`, `tick`, `auto_start_loop` |
| `backend/app/workflow/finish.py` | `finish_workflow(..., merged=False)` calls `auto_start.request`; `mark_merged`, `_accept_pr_closed` pass `merged=True` |
| `backend/app/git/service.py` | `settle_done` passes `merged=True`; `apply_status` calls `auto_start.on_merged` |
| `backend/app/main.py` | start and stop `auto_start_loop` |
| `backend/tests/conftest.py` | autouse fixture: the loop never ticks by itself in tests |
| `backend/tests/workflow/test_auto_start.py` | new: the rule |
| `backend/tests/workflow/test_auto_start_migration.py` | new: the migration |
| `backend/tests/projects/test_projects.py` | the option round-trip |
| `backend/tests/git/test_tracking.py` | merge seen after the finish |
| `frontend/src/lib/api-types.ts` | regenerated (`npm run gen:api`) |
| `frontend/src/lib/workflow.ts` | the setting's texts |
| `frontend/src/components/project/WorkflowSettings.tsx` (+ test) | checkbox, limit, notes, read-only line |
| `frontend/src/components/project/__tests__/fixture.ts` | new fields |
| `frontend/src/components/task/ActivityThread.tsx` (+ test) | five event kinds |

## Conventions for every step
- Backend commands run from `backend/`; frontend ones from `frontend/`.
- Focused backend tests: `megoocolab-runner services run test -- uv run pytest <paths> -q`. Never two pytest commands at once.
- Lint: `uvx ruff check <changed .py files>` (the repo has no ruff config; fix only what your change introduced).
- Commits: Conventional Commits with the ticket, e.g. `feat(workflow): … (MC-307)`, body says why, ending with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- Local imports with a `# local: …` comment where a module cycle exists (the codebase's pattern: git ↔ workflow, finish ↔ engine).

## Shared test helpers (`backend/tests/workflow/test_auto_start.py`, created in step 3)

```python
"""Auto-start (MC-307): a finished sprint task starts the next one of its sprint."""

import uuid

from sqlalchemy import select, update

from app.core.db import SessionLocal
from app.tasks.models import Task
from app.workflow import auto_start, engine, finish
from app.workflow.models import AutoStartRequest, Stage, WorkflowStatus
from tests.agent_runs.test_dispatch import _task
from tests.workflow.test_engine import _board, _events, _runs, _wf
from tests.workflow.test_review_done import _patch_project

SPRINT = "Sprint 14"


def _columns(tc) -> dict[str, dict]:
    """Backlog and To Do are both `before`; the To-do column is the last of them."""
    cols = sorted(tc.get("/api/projects/PAY/columns").json(), key=lambda c: c["position"])
    before = [c for c in cols if c["category"] == "before"]
    first = lambda cat: next(c for c in cols if c["category"] == cat)  # noqa: E731
    return {"backlog": before[0], "todo": before[-1], "working": first("working"), "done": first("done")}


def _sprint(tc, *, start=True) -> str:
    r = tc.post("/api/projects/PAY/sprints",
                json={"name": SPRINT, "goal": "", "start_date": "2026-12-01", "end_date": "2026-12-12"})
    assert r.status_code == 201, r.text
    if start:
        assert tc.post(f"/api/sprints/{r.json()['id']}/start").status_code == 200
    return r.json()["id"]


def _in_sprint(tc, key, sprint_id):
    assert tc.put(f"/api/tasks/{key}/sprint", json={"sprint_id": sprint_id}).status_code == 200


async def _setup_sprint(db, tc, *, on=True, start=True):
    """PAY-1 (the task that finishes) in a sprint; the option turned on by the manager."""
    b = await _board(db, tc)
    sprint_id = _sprint(tc, start=start)
    _in_sprint(tc, b.key, sprint_id)
    if on:
        _patch_project(tc, auto_start_next=True)
    return b, sprint_id, _columns(tc)


def _next(tc, b, sprint_id, cols, title="Next", column="todo", **body) -> dict:
    """A card assigned to the board's agent, in `column`, in the sprint (None: the backlog)."""
    t = _task(tc, b.agent, title=title, column_id=cols[column]["id"], **body)
    if sprint_id:
        _in_sprint(tc, t["key"], sprint_id)
    return t


async def _finish_now(task_id, outcome="merged_local", *, merged=False):
    """The task's workflow finishes with this outcome, as the end of the Done stage calls finish_workflow."""
    async with SessionLocal() as s:
        task = await s.get(Task, task_id)
        wf = await engine.lock_task(s, task, create=True)
        wf.stage, wf.status, wf.finish_outcome = Stage.done, WorkflowStatus.running, outcome
        await finish.finish_workflow(s, wf, task, None, merged=merged)
        await s.commit()


async def _request(task_id) -> AutoStartRequest | None:
    async with SessionLocal() as s:
        return await s.get(AutoStartRequest, task_id)


async def _column_of(task_id) -> uuid.UUID:
    async with SessionLocal() as s:
        return (await s.get(Task, task_id)).column_id
```
Every test uses `tc = tc_factory(lifespan=True)` as `test_engine.py` does.

## The module `backend/app/workflow/auto_start.py` (built in steps 3–6)

```python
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
    AutoStartRequest, AutoStartState, FinishingOption, TaskWorkflow, WorkflowStatus,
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


# ---- at the finish (step 3) ----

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


# ---- a merge seen after the finish (step 5) ----

async def on_merged(db: AsyncSession, wf: TaskWorkflow, task: Task) -> None:
    """A pull request of a finished workflow turned merged: once every one is, a waiting request is pending."""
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


# ---- the rule, in the API process (steps 4, 5 and 6) ----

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
    """The To-do column's cards of the sprint, in board order, that could start (step 5 adds the filters)."""
    ...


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
```

`_candidates` in full (step 5; step 4 ships a simpler version, see step 4):
```python
async def _candidates(db, finished: Task, todo: BoardColumn) -> list[Task]:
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
```

If `from app.workflow.finish import OUTCOME_OF` or `from app.workflow import board, engine` at module level raises a circular-import error when `main.py` imports this module, move that import into the functions that use it with a `# local: …` comment; nothing else changes.

---

## Step 1: Add the project columns, the request table and the migration
**Files:** `backend/app/projects/models.py`, `backend/app/workflow/models.py`, new `backend/migrations/versions/<rev>_auto_start.py`, new `backend/tests/workflow/test_auto_start_migration.py`.

**Test first** — `tests/workflow/test_auto_start_migration.py`, following `tests/workflow/test_test_baseline_migration.py` (`_load_migration` globbing `*_auto_start.py`, `_column(table, column)` reading `information_schema.columns`):
- `test_the_migration_follows_the_agent_run_context_migration`: `down_revision == "fac1ce4feb51"` (the head today; if `develop` moved, the single head at build time).
- `projects.auto_start_next`: not nullable, default contains `false`; `auto_start_limit`: not nullable, default `1`; `auto_start_by`: nullable.
- `test_the_limit_is_checked`: in a session, `UPDATE projects SET auto_start_limit = 0` on a project created with `make_project`-style insert (or any existing row made via `tests.factories`) raises `IntegrityError`; roll back.
- `auto_start_requests` exists with columns `task_id, project_id, state, created_at, handled_at`; `state` not nullable.

Run: `megoocolab-runner services run test -- uv run pytest tests/workflow/test_auto_start_migration.py -q` → fails (no migration file).

**Models.** `Project` (after `record_test_baseline`):
```python
    # MC-307: when a sprint task's workflow finishes with merged work, the next To-do card of the sprint starts,
    # on behalf of the manager who turned this on (set on off->on, cleared on on->off); at most auto_start_limit
    # agent cards in progress
    auto_start_next: Mapped[bool] = mapped_column(default=False, server_default=false())
    auto_start_limit: Mapped[int] = mapped_column(default=1, server_default="1")
    auto_start_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_projects_auto_start_by_users"))
```
and `__table_args__ = (CheckConstraint("auto_start_limit BETWEEN 1 AND 10", name="ck_projects_auto_start_limit"),)` (import `CheckConstraint`).

`app/workflow/models.py` (after `WorkflowTestRun`):
```python
class AutoStartState(StrEnum):
    waiting_merge = "waiting_merge"  # finished, its pull request not merged yet
    pending = "pending"              # the API's auto-start loop runs the rule for it
    done = "done"
    failed = "failed"                # the rule raised: logged, never retried


class AutoStartRequest(Base):
    """MC-307: run the auto-start rule once for this finished task (app/workflow/auto_start.py)."""

    __tablename__ = "auto_start_requests"
    __table_args__ = (
        Index("ix_auto_start_requests_pending", "created_at", postgresql_where=text("state = 'pending'")),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE", name="fk_auto_start_requests_task_id_tasks"), primary_key=True)
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE", name="fk_auto_start_requests_project_id_projects"), index=True)
    state: Mapped[AutoStartState] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
```

**Migration:** `megoocolab-runner services run migrate -- bash scripts/makemigration.sh "auto_start"`. Check it adds the 3 columns, the FK `fk_projects_auto_start_by_users`, the table with its two FKs, the project index and the partial index, and nothing else. Autogenerate does not see a check constraint on an existing table: add `op.create_check_constraint("ck_projects_auto_start_limit", "projects", "auto_start_limit BETWEEN 1 AND 10")` after the columns in `upgrade()` and `op.drop_constraint("ck_projects_auto_start_limit", "projects", type_="check")` first in `downgrade()`.
Then: `megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head"` → passes.

Run the test again → passes. `uvx ruff check app/projects/models.py app/workflow/models.py tests/workflow/test_auto_start_migration.py`.
Commit: `feat(workflow): projects keep the auto-start option and finished tasks get a request row (MC-307)`.

## Step 2: Read and change the option through the project API
**Files:** `backend/app/projects/schemas.py`, `backend/app/projects/service.py`, `backend/app/projects/router.py`, `backend/tests/projects/test_projects.py`.

**Tests first** in `tests/projects/test_projects.py`, in the style of `test_record_test_baseline_setting` (`_manager_with_team`, `_create`, `_member_ids`, `make_user`, `login`):
- `test_auto_start_setting`: created project has `auto_start_next False`, `auto_start_limit 1`, `auto_start_by None`, `auto_start_by_name None`. PATCH `{"auto_start_next": true, "auto_start_limit": 3}` → 200, `auto_start_by == manager id`, `auto_start_by_name == manager name`; GET shows the same. An `AuditLog` row with action `project.auto_start_changed` and `data == {"on": True}`. A viewer member gets 403 on PATCH.
- `test_auto_start_limit_bounds`: `auto_start_limit` 0 and 11 → 422; 10 → 200.
- `test_auto_start_starter_changes_only_on_off_to_on`: a second manager (another `make_user(role=Role.manager)` added to the team, own client) PATCHes `{"auto_start_next": true, "record_test_baseline": false}` while it is already on → `auto_start_by` still the first manager, no second audit row; PATCH `{"auto_start_next": false}` → `auto_start_by None`, audit `{"on": False}`; on again by the second manager → `auto_start_by` is the second manager.

Run: `megoocolab-runner services run test -- uv run pytest tests/projects/test_projects.py -q` → the new tests fail.

**Implementation:**
- `ProjectPatch`: `auto_start_next: bool | None = None`, `auto_start_limit: int | None = Field(default=None, ge=1, le=10)`.
- `ProjectOut`: `auto_start_next: bool`, `auto_start_limit: int`, `auto_start_by: uuid.UUID | None`, `auto_start_by_name: str | None`.
- `project_out`: `starter = await db.get(User, project.auto_start_by) if project.auto_start_by else None`; pass the four fields (`auto_start_by_name=starter.name if starter else None`).
- `router.update_project`, after `record_test_baseline`:
```python
    if body.auto_start_next is not None and body.auto_start_next != project.auto_start_next:
        # the starter is who turned it on: another manager saving other options does not take it over
        project.auto_start_next = body.auto_start_next
        project.auto_start_by = user.id if body.auto_start_next else None
        await audit.record(db, "project.auto_start_changed", actor_id=user.id, target_type="project",
                           target_id=project.id, data={"on": body.auto_start_next})
    if body.auto_start_limit is not None:
        project.auto_start_limit = body.auto_start_limit
```
Run again → pass. Also `megoocolab-runner services run test -- uv run pytest tests/projects -q`. Ruff on the changed files.
Commit: `feat(projects): managers turn auto-start on and set its limit (MC-307)`.

## Step 3: The finish records an auto-start request
**Files:** new `backend/app/workflow/auto_start.py` (module docstring, imports, constants, `_now`, `_key`, `_note`, `_in_active_sprint`, `_followed_prs`, `request`, `_request`, `_add` — exactly as in "The module" above), `backend/app/workflow/finish.py`, `backend/app/git/service.py`, new `backend/tests/workflow/test_auto_start.py` (the shared helpers above, plus tests).

**Tests first** (all `tc = tc_factory(lifespan=True)`, setup with `_setup_sprint`):
- `test_option_off_records_nothing`: `on=False`; `_finish_now` → `_request` is None, no `auto_start.*` events (`_events(task_id, "auto_start.nothing")` empty).
- `test_a_local_merge_records_a_pending_request`: `_finish_now(..., "merged_local")` → state `pending`; PAY-1 is in Done.
- `test_merged_by_the_caller_records_a_pending_request`: `_finish_now(..., "pr_opened", merged=True)` → `pending`.
- `test_kept_branch_leaves_a_not_merged_note`: `"branch_kept"` → no request; one `auto_start.nothing` with `{"reason": "not_merged"}`. Same for `"branch_pushed"` and `None` (parametrize).
- `test_an_unfollowed_pull_request_is_not_merged`: `"pr_opened"`, no tracked row → `not_merged`.
- `test_sprint_not_active_is_silent`: `start=False` → no request, no event; also a task with no sprint (`_board` alone + option on) → silent.
- `test_a_manual_drag_to_done_records_nothing`: `tc.post(f"/api/tasks/{b.key}/move", json={"column_id": cols["done"]["id"]})` (no workflow) → no request.
- `test_twice_makes_one_request`: call `auto_start.request` twice on a finished wf in one session → one row, still `pending`.
- `test_an_error_in_request_leaves_the_finish`: `monkeypatch.setattr(auto_start, "_request", boom)` where `boom` raises `RuntimeError` → `_finish_now` commits; `(await _wf(id)).status == "finished"`, PAY-1 in Done, no request.

Run: `megoocolab-runner services run test -- uv run pytest tests/workflow/test_auto_start.py -q` → fail (no module / no `merged` keyword).

**Implementation:**
- `finish_workflow(db, wf, task, actor_id, *, tell=True, merged=False)`; docstring adds "`merged`: the caller saw the work merged (a merge seen, Mark merged, a closed pull request accepted as done)". Last line of the function:
```python
    from app.workflow import auto_start  # local: auto_start imports the engine, which imports this module

    await auto_start.request(db, wf, task, merged=merged)
```
- `mark_merged` and `_accept_pr_closed`: `await finish_workflow(db, wf, task, user.id, merged=True)`.
- `git/service.settle_done`: `await finish.finish_workflow(db, wf, task, None, merged=True)`.

Run again → pass. Then `megoocolab-runner services run test -- uv run pytest tests/workflow/test_review_done.py tests/git/test_tracking.py tests/git/test_agent_review.py -q -n auto` → still green. Ruff on changed files.
Commit: `feat(workflow): a finished sprint task records an auto-start request (MC-307)`.

## Step 4: The rule starts the first To-do card of the sprint
**Files:** `backend/app/workflow/auto_start.py` (`tick`, `_handle`, `_run`, `_in_progress`, `_start`, and a first `_candidates`), `backend/tests/workflow/test_auto_start.py`.

In this step `_candidates` keeps only these filters (step 5 replaces it with the full version): `Task.column_id == todo.id, Task.sprint_id == finished.sprint_id, on_board(), Task.assignee_agent_id.is_not(None)`, ordered by `Task.position, Task.number`.

**Tests first** (finish with `_finish_now(b.task_id)` then `await auto_start.tick()`):
- `test_the_next_card_starts_as_the_starter`: one `_next` card → it is in `cols["working"]`; `_wf` running at brainstorm; its one run has `requested_by == b.manager.id`; its `workflow.started` event `actor_user_id == b.manager.id`; its `status_changed` has `by == "workflow"`; `auto_start.started` on it `{"after": "PAY-1"}`; `auto_start.started_next` on PAY-1 `{"key": <its key>}`; request state `done` with `handled_at` set.
- `test_board_order_is_respected`: two cards; move the second above the first with `tc.post(f"/api/tasks/{second}/move", json={"column_id": todo, "before_key": None, "after_key": first_key})` (or set `position` with an UPDATE) → the top one starts, the other stays.
- `test_backlog_cards_are_not_taken`: a sprint card in `column="backlog"` only → nothing moves; `auto_start.nothing` `{"reason": "none_eligible", "sprint": "Sprint 14"}`.
- `test_the_limit_counts_agent_cards_in_progress`: a `_next` card UPDATEd into the working column → at limit 1 nothing starts, note `{"reason": "limit", "count": 1, "limit": 1}`. A card assigned to a person (`assignee_user_id` = manager, no agent) in working does not count. With `_patch_project(tc, auto_start_limit=2)` the next card starts (use a fresh setup per case).
- `test_no_starter`: set `auto_start_by` NULL by UPDATE → `{"reason": "no_starter"}`; a deactivated starter (`status="deactivated"`) → same.
- `test_option_turned_off_before_the_tick_is_silent`: turn it off after the finish → request `done`, no event, nothing moves. Same when the sprint is completed (`POST /api/sprints/{id}/complete` with `{"move_open_to": "backlog"}`).
- `test_no_working_column`: UPDATE the working column's category to `review` → `{"reason": "no_column"}`.
- `test_an_error_in_the_rule_fails_the_request_once`: `monkeypatch.setattr(auto_start, "_run", boom)` → after `tick` state `failed`; a second `tick` leaves it and calls nothing.

Run: `megoocolab-runner services run test -- uv run pytest tests/workflow/test_auto_start.py -q` → new tests fail.

**Implementation:** `tick`, `_handle`, `_run`, `_in_progress`, `_start` as in "The module" above.

Run again → pass. `megoocolab-runner services run test -- uv run pytest tests/workflow/test_engine.py -q -n auto` stays green. Ruff.
Commit: `feat(workflow): a pending auto-start request moves the next sprint card to In Progress (MC-307)`.

## Step 5: Skip cards that cannot start, and try the next one
**Files:** `backend/app/workflow/auto_start.py` (`_candidates` full version), `backend/tests/workflow/test_auto_start.py`.

**Tests first** (each: an ineligible card on top, an eligible one below; the eligible one starts and the other stays in To Do):
- `test_other_sprints_and_the_backlog_are_skipped`: a card in another (planned) sprint, a card with no sprint (`_next(..., sprint_id=None)`).
- `test_cards_without_an_agent_are_skipped`: `_task`-like POST with no `assignee_agent_id` (or assigned to the manager).
- `test_epics_and_subtasks_are_skipped`: `type="epic"`, and `type="subtask"` with `parent_id` the epic; if the API refuses an agent on them, set `assignee_agent_id` by UPDATE.
- `test_blocked_cards_are_skipped`: a `blocks` link from a Backlog task (`POST /api/tasks/{blocker}/links {"target_key": top, "kind": "blocks"}`) → top skipped. A blocker in Done does not block: the top card starts.
- `test_cards_with_a_workflow_that_is_not_idle_are_skipped` (parametrize `paused`, `waiting_human` + needs `escalation`, `running`): insert a `TaskWorkflow(task_id=…, status=…, needs=…, sessions={})` for the top card.
- `test_a_refused_card_is_noted_and_the_next_starts`: wrap `engine._usable_agent` so it raises `HTTPException(403, "cannot_use_agent")` for the top card's id and calls the original otherwise → PAY-1 gets `auto_start.skipped` `{"key": top, "reason": "cannot_use_agent", "by": <manager name>}`; the second card starts; the top card has no workflow and is still in To Do.

Run → the filter tests fail (the refused-card test may already pass).

**Implementation:** replace `_candidates` with the full version above (blocked subquery with `aliased(Task)`, outer join on `TaskWorkflow`, `Task.type.in_(engine.WORKFLOW_TYPES)`).

Run again → pass. Ruff.
Commit: `feat(workflow): auto-start skips blocked, busy and non-agent cards and tries the next one (MC-307)`.

## Step 6: A merge seen after the finish turns the request pending
**Files:** `backend/app/workflow/auto_start.py` (`on_merged`), `backend/app/git/service.py` (`apply_status`), `backend/tests/git/test_tracking.py`.

**Tests first** in `tests/git/test_tracking.py` (fixtures `github`, helpers `_connection`, `_link`, `_finished_waiting`, `_refresh`; sprint helpers imported from `tests.workflow.test_auto_start`: `_sprint`, `_in_sprint`, `_columns`, `_request`, `_column_of`; card via `tests.agent_runs.test_dispatch._task`). Before Done begins: create and start the sprint, put PAY-1 in it, `_patch_project(tc, auto_start_next=True)`, add a To-do sprint card for the agent. Easiest: pass a `link` callable to `_to_finish_reviewed` that does the linking and this setup, or do it before `_finished_waiting`.
- `test_no_review_waits_for_the_merge_then_starts_the_next`: `_finished_waiting(..., review=False)` → workflow finished; request `waiting_merge`; one `auto_start.waiting_merge` event on PAY-1. `_refresh` while open → still `waiting_merge`. `github.set(state="closed", merged=True)`, `_refresh` → `pending`. `await auto_start.tick()` → the card is in the working column.
- `test_a_closed_pull_request_never_starts`: `review=False`, `github.set(state="closed")`, `_refresh` → still `waiting_merge`.
- `test_human_review_starts_after_the_merge`: `review=True`; `github.set(state="closed", merged=True)`, `_refresh` → workflow finished, request `pending` (via `settle_done`, `merged=True`), no `auto_start.waiting_merge` event; `tick` starts the card.

Run: `megoocolab-runner services run test -- uv run pytest tests/git/test_tracking.py -q` → the no-review test fails at `pending`.

**Implementation:** `on_merged` as in "The module". In `apply_status`, replace the last block:
```python
    if wf is not None:
        from app.workflow.models import WorkflowStatus  # local: the workflow imports this module

        finished_before = wf.status == WorkflowStatus.finished
        await settle_done(db, wf, task, await pull_requests_of_task(db, task_id))
        if finished_before and status.state == "merged":
            from app.workflow import auto_start  # local: the workflow imports this module

            await auto_start.on_merged(db, wf, task)
```
Run again → pass; also `tests/git/test_back_merge_tracking.py tests/git/test_merge_confirmation.py` with `-n auto`. Ruff.
Commit: `feat(git): a pull request merged after the finish lets auto-start go on (MC-307)`.

## Step 7: Run the rule in the API process every 5 seconds
**Files:** `backend/app/workflow/auto_start.py` (`auto_start_loop`), `backend/app/main.py`, `backend/tests/conftest.py`, `backend/tests/workflow/test_auto_start.py`.

**Tests first:**
- In `tests/conftest.py`, an autouse fixture so the lifespan's loop never ticks during a test (tests call `tick()` themselves):
```python
@pytest.fixture(autouse=True)
def _quiet_auto_start(monkeypatch):
    """The API's auto-start loop waits an hour in tests: they run auto_start.tick() themselves."""
    from app.workflow import auto_start

    monkeypatch.setattr(auto_start, "TICK_SECONDS", 3600)
```
- `test_the_loop_ticks_until_stopped` (no client): `monkeypatch.setattr(auto_start, "TICK_SECONDS", 0.01)`, patch `auto_start.tick` with a counter coroutine; run `auto_start_loop(stop)` as a task, wait until the counter ≥ 2, `stop.set()`, the task ends within 1 s. A `tick` that raises is logged and the loop goes on (counter keeps rising).
- `test_the_lifespan_starts_the_loop`: patch `app.main.auto_start_loop` is awkward; instead assert `"auto_start_loop" in inspect.getsource(app.main.lifespan)`? No — use the behaviour: with `TICK_SECONDS = 0.05` set before `tc_factory(lifespan=True)`, set up a sprint, `_finish_now`, then `_until` (from `tests.workflow.test_engine`) the next card is in the working column.
- `test_end_to_end_local_merge`: `_patch_project(tc, finishing_option="merge_local")` and the sprint setup before Done, drive with `_to_finish` (from `tests.workflow.test_review_done`), `_report(run, "merged_local", pr_url=None)`, `_finish(b.manager.id, run, "completed")` → request `pending`; `tick()` → the next card starts.

Run → the loop tests fail (no `auto_start_loop` in the lifespan).

**Implementation:** `auto_start_loop` as in "The module". `main.py`: `from app.workflow.auto_start import auto_start_loop` next to `from app.triggers.fire import trigger_loop`; in `lifespan` after `trigger_task`:
```python
    # and auto-start, for the same reason: the runs it queues go to this process's runners (MC-307)
    auto_start_task = asyncio.create_task(auto_start_loop(stop_routing))
```
and in `finally`, after the trigger task's wait: `with contextlib.suppress(Exception): await asyncio.wait_for(auto_start_task, 5)`.

Run again → pass; `megoocolab-runner services run test -- uv run pytest tests/workflow tests/mcp tests/triggers -q -n auto` → green. Ruff.
Commit: `feat(workflow): the API runs auto-start requests every 5 seconds (MC-307)`.

## Step 8: The setting in Project settings → Workflow
**Files:** `frontend/src/lib/api-types.ts` (generated), `frontend/src/lib/workflow.ts`, `frontend/src/components/project/WorkflowSettings.tsx`, `frontend/src/components/project/__tests__/WorkflowSettings.test.tsx`, `frontend/src/components/project/__tests__/fixture.ts`.

First `npm ci` if `node_modules` is missing, then `npm run gen:api` (picks up step 2's fields). Add to `fixture.ts`: `auto_start_next: false, auto_start_limit: 1, auto_start_by: null, auto_start_by_name: null`; add the same four to the test's local `project`.

**Texts** (`workflow.ts`, after `DOCS_HELP`):
```ts
/** Auto-start (MC-307): the project option, its limit and the notes that follow the finishing option. */
export const AUTO_START_LABEL = "Start the next sprint task automatically when one finishes";
export const AUTO_START_LIMIT_LABEL = "At most this many tasks in progress at once";
export const AUTO_START_HELP =
  "When a task's workflow finishes and its work is merged, the first card in To Do of the active sprint that is " +
  "assigned to an agent and not blocked moves to In Progress, and its agent starts.";
export const AUTO_START_NEEDS_SPRINTS = "Needs sprints";
export function autoStartBy(name: string): string {
  return `Tasks start on behalf of ${name}, who turned this on.`;
}
/** What the finishing option means for auto-start; null when the next task starts right at the finish. */
export function autoStartNote(finishing: FinishingOption, review: PrReview): { warn: boolean; text: string } | null {
  if (review !== "none" || finishing === "merge_local") return null;
  if (finishing === "keep_branch") return { warn: true, text: "With Keep the branch nothing is merged, so no task starts next." };
  return { warn: false, text: "With a pull request and no review, the next task starts when MegooColab sees the pull request merged." };
}
export function autoStartSummary(on: boolean, limit: number): string {
  return on ? `On, at most ${limit} in progress` : "Off";
}
```

**Tests first** (`WorkflowSettings.test.tsx`):
- update `saves finishing option`'s `toEqual` body with `auto_start_next: false, auto_start_limit: 1`;
- ticking `AUTO_START_LABEL` shows the limit field (`getByLabelText(AUTO_START_LIMIT_LABEL)`, hidden before) and the help; set it to 3, Save → body has `auto_start_next: true, auto_start_limit: 3`;
- loads `{auto_start_next: true, auto_start_limit: 2, auto_start_by_name: "Ann"}` → box checked, field 2, "Tasks start on behalf of Ann, who turned this on.";
- with the box ticked: pull request + review None shows the merge note; Keep the branch shows the warning (`text-amber`); Merge locally and review Human show neither;
- `sprints_enabled: false` → the checkbox is disabled and "Needs sprints" shows;
- read-only (`canEdit=false`): the label and "On, at most 1 in progress" (or "Off").

Run: `npx vitest run src/components/project/__tests__/WorkflowSettings.test.tsx` → fail.

**Implementation:** form state adds `auto_start_next`, `auto_start_limit`. After the Reviewer select, a block like the other checkboxes: the checkbox (`disabled={!project.sprints_enabled}`), `AUTO_START_HELP` under it (`ml-6 text-xs text-muted-foreground`), `AUTO_START_NEEDS_SPRINTS` when sprints are off; when on: `<Input type="number" min={1} max={10} label={AUTO_START_LIMIT_LABEL} value={form.auto_start_limit} onChange={(e) => setForm({ ...form, auto_start_limit: Number(e.target.value) })} />`, the `autoStartNote(form.finishing_option, form.pr_review)` line (`text-amber` when `warn`), and `autoStartBy(project.auto_start_by_name)` when the saved project is on with a name. Read-only view: a block after Pull request review with `AUTO_START_LABEL` and `autoStartSummary(...)`.

Run again → pass; `npx tsc --noEmit`; `npx eslint src/lib/workflow.ts src/components/project/WorkflowSettings.tsx src/components/project/__tests__/WorkflowSettings.test.tsx src/components/project/__tests__/fixture.ts`.
Commit: `feat(project): the Workflow settings turn auto-start on and set its limit (MC-307)`.

## Step 9: Show the auto-start lines in the task's activity
**Files:** `frontend/src/components/task/ActivityThread.tsx`, `frontend/src/components/task/__tests__/ActivityThread.test.tsx`.

**Tests first** in the "ActivityThread workflow events" block, with its `ev`/`rows` helpers, each line without "The agent" or an actor:
- `auto_start.started {after: "PAY-12"}` → "Started automatically after PAY-12 finished";
- `auto_start.started_next {key: "PAY-13"}` → "Started PAY-13 next";
- `auto_start.waiting_merge {}` → "Waiting for the pull request to merge before starting the next task";
- `auto_start.nothing`: `{reason: "none_eligible", sprint: "Sprint 14"}` → "No task to start next in Sprint 14"; `{reason: "limit", count: 1, limit: 1}` → "Nothing started next: 1 agent task is already in progress (limit 1)"; `{reason: "limit", count: 2, limit: 2}` → "Nothing started next: 2 agent tasks are already in progress (limit 2)"; `{reason: "not_merged"}` → "Nothing started next: this task's work was not merged"; `{reason: "no_starter"}` → "Nothing started next";
- `auto_start.skipped {key: "PAY-14", reason: "cannot_use_agent", by: "Ann"}` → "Couldn't start PAY-14: Ann can no longer use its agent"; `{key: "PAY-14", reason: "agent_not_bound"}` → "Couldn't start PAY-14".

Run: `npx vitest run src/components/task/__tests__/ActivityThread.test.tsx` → fail.

**Implementation:** cases in `describeWorkflowEvent` (use the file's `str`/`num` helpers; `str(...) ?? "a task"` for missing keys, `str(data.sprint) ?? "the sprint"`), and the five kinds added to `STANDALONE`.

Run again → pass; `npx tsc --noEmit`; `npx eslint src/components/task/ActivityThread.tsx src/components/task/__tests__/ActivityThread.test.tsx`.
Commit: `feat(task): the activity says when auto-start started a task or why it didn't (MC-307)`.

---

## Self-review
- Setting off by default, managers only, limit 1–10, starter on off→on, audit: steps 1–2.
- Request in the finish's transaction, once per task, never undoing the finish; waiting for the merge; not-merged note: step 3.
- Rule in the API process, own transaction, advisory lock, limit by agent cards in working columns, last `before` column, board order, starter, refusals → next card, all notes, failed-once: steps 4–5, 7.
- Merge seen after the finish (poll/webhook in the worker only flips the row; the API starts it): step 6.
- Frontend setting and activity lines: steps 8–9.
- Deliberately not done: Playwright (optional in the design); avoiding `read_by_acting` for the starter's notifications (design risk, kept as is); filling several slots; deferred items.

## Final verification
- Migration: from `backend/`, `megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head"`.
- Backend, whole suite in parallel: from `backend/`, `megoocolab-runner services run test -- uv run pytest -q -n auto`.
- Frontend: from `frontend/`, `npx tsc --noEmit`, `npm test`, and `npx eslint` on the changed frontend files.
