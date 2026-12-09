# MC-322 implementation plan: "Try again" and "Ask a specific agent" for a question that went to a person

**Goal:** a question to another project that went to a person can be sent back to that project's agents with one click (the same routing, or one chosen agent), infrastructure failures no longer count as tries, and the question says why it went to a person.

**Architecture:** `a2a/routing.py` gains a run-ending classifier (`run_ending`), a single "go to a person" helper (`_to_human`) that stores a reason code and re-sends both notices after a re-send, a system-retry counter, and a `skip_agent_id` on `route_question`. `a2a/service.py` gains `may_resend`, `retry`, `assign`, `human_reason` and `question_agents`; `a2a/router.py` exposes `POST /retry`, `POST /assign` and `GET /agents`. The frontend gets one new component, `ResendActions`, used as buttons on the question page and as text links in the task's `ProjectWaitBanner`.

## Conventions for every step

- Branch: `megoo/MC-322-questions-to-other-projects-try-again-an` (already checked out). One commit per step. Subject `type(area): what changed (MC-322)`; body says why; it ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- TDD: write the test, run it and watch it fail, implement, run it again and watch it pass.
- Backend commands run from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths> -q`. Before each backend commit run `megoocolab-runner services run test -- uv run pytest tests/a2a tests/agent_runs tests/core/test_migrations.py -q -n auto`. Never run two pytest commands at once.
- Migrations from `backend/`: `megoocolab-runner services run migrate -- bash scripts/makemigration.sh "<message>"`.
- Frontend commands from `frontend/` (run `npm ci` first if `node_modules` is missing): `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <changed files>`. Don't reformat files you don't otherwise change.
- Words: **try** (a run that counts), **system retry** (infrastructure failure, not a try), **re-send** (a person's "Try again" / "Ask a specific agent"), **preference** (`prefer_agent_id`, `prefer_program`, `prefer_only`).

## File map

| File | Change |
|---|---|
| `backend/app/a2a/models.py` | `HumanReason` enum; columns `tries`, `human_reason`, `resends`, `system_retries`, `resent_by_user_id` |
| `backend/migrations/versions/<rev>_question_resend.py` (new, generated) | the five columns, server defaults, named FK |
| `backend/app/agent_runs/service.py` | `shutting_down` joins `RUNNER_FAILURE_CODES` |
| `backend/app/a2a/routing.py` | constants, `run_ending`, `record_try`, `_to_human`, `agent_state`, `route_question(skip_agent_id=)`, new fallback rule, `on_answer_run_finished` rewrite |
| `backend/app/a2a/service.py` | `reject` records `rejected`; `may_resend`, `human_reason`, `question_agents`, `retry`, `assign`; `question_out` new fields |
| `backend/app/a2a/schemas.py` | `HumanReasonOut`, `QuestionAgent`, `AssignIn`; `QuestionOut` fields |
| `backend/app/a2a/router.py` | `POST /api/questions/{id}/retry`, `POST /api/questions/{id}/assign`, `GET /api/questions/{id}/agents`; `target_agents` uses `routing.agent_state` |
| `backend/app/workflow/schemas.py`, `backend/app/workflow/router.py` | `ProjectWaitOut` fields and `_project_waits` |
| `backend/tests/a2a/test_resend.py` (new) | re-send endpoints, permissions, limit, agents list |
| `backend/tests/a2a/test_routing.py`, `test_review_fixes.py`, `test_waits.py`, `test_models.py` | run endings, reasons, notices, project waits |
| `backend/tests/a2a/test_resend_migration.py` (new) | migration head and columns |
| `frontend/src/lib/api-types.ts` | regenerated |
| `frontend/src/lib/questions.ts` | `RESEND_LIMIT`, `TRY_OUTCOME_TEXT`, `QuestionAgent` type, `questionKeys.agents`, `useQuestionAgents`, "Waiting for &lt;agent&gt;" in `statusLine` / `waitStatusLine` |
| `frontend/src/components/questions/ResendActions.tsx` (new) | Try again, Ask a specific agent ▾ picker, counter |
| `frontend/src/components/questions/QuestionView.tsx` | reason line, who-asked line, `ResendActions` above the Answer card |
| `frontend/src/components/questions/ProjectWaitBanner.tsx` | short reason, `ResendActions` as links |
| `frontend/src/components/task/ActivityThread.tsx` | `question_resent` text |
| `frontend/src/components/questions/__tests__/ResendActions.test.tsx` (new), `Questions.test.tsx`, `ProjectWaitBanner.test.tsx`, `task/__tests__/ActivityThread.test.tsx`, fixtures in `chats/__tests__/ChatParts.test.tsx`, `app/(app)/__tests__/trails.test.tsx` | tests |
| `frontend/e2e/questions-resend.spec.ts` (new) | Playwright: fall back to a person, Try again, the fake agent answers |

## Shared contracts

### Contract A: model (`backend/app/a2a/models.py`)

```python
class HumanReason(StrEnum):
    all_tried = "all_tried"  # every agent it could go to has tried
    tries_used = "tries_used"  # MAX_ATTEMPTS tries in this round
    system_retries_used = "system_retries_used"  # the runner kept dropping the run
    no_agent = "no_agent"  # after a try, a system retry or a re-send, no bound agent is left


TRY_OUTCOMES = ("failed", "no_answer", "stopped", "rejected", "violation")

# on Question, after `attempts`:
    # one {"agent_id", "outcome"} per try of the current round (outcome in TRY_OUTCOMES), kept with tried_agent_ids
    tries: Mapped[list] = mapped_column(MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb"))
    human_reason: Mapped[str | None] = mapped_column(String(30))  # HumanReason while with a person
    resends: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # never reset
    system_retries: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # in the current round
    resent_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="a2a_questions_resent_by_user_id_fkey")
    )
```

### Contract B: routing (`backend/app/a2a/routing.py`)

```python
MAX_ATTEMPTS = 3
RESEND_LIMIT = 3  # re-sends per question, "Try again" and "Ask a specific agent" together
SYSTEM_RETRY_CAP = 5  # system retries in a round before the question goes to a person
# a failed run's reasons that are the runner's or the connection's, not the agent's
SYSTEM_FAILURES = frozenset({"runner_disconnected", "busy", "shutting_down"})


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


def record_try(q: Question, agent_id: uuid.UUID, outcome: str) -> None:
    aid = str(agent_id)
    if aid not in (q.tried_agent_ids or []):
        q.tried_agent_ids = [*(q.tried_agent_ids or []), aid]
    q.tries = [*(q.tries or []), {"agent_id": aid, "outcome": outcome}]


async def agent_state(db: AsyncSession, a: Agent) -> str:
    """"free", "busy" or "offline", as askers and the picker see an agent."""
    online = registry.is_available(a.id) and registry.agent_supports(a.id, WORKFLOW_CAPABILITY)
    if not online:
        return "offline"
    return "busy" if await active_runs(db, a.id) >= a.max_concurrent_runs else "free"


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

    await waits.notify_asker(db, q, "human")
```

`route_question(db, question_id, skip_agent_id: uuid.UUID | None = None)`: the candidates are `[a for a in await candidates(db, q) if a.id != skip_agent_id]`; when no agent is claimed:

```python
        if (q.tried_agent_ids or q.system_retries or q.resends) and not await _untried_bound(db, q):
            await _to_human(db, q, HumanReason.all_tried if q.tried_agent_ids else HumanReason.no_agent)
        return None  # otherwise it waits for a runner
```

`on_answer_run_finished` after the "still another active run" check:

```python
    if ending == "system":
        q.system_retries += 1
        if q.system_retries >= SYSTEM_RETRY_CAP:
            await _to_human(db, q, HumanReason.system_retries_used)
            return
        q.status = QuestionStatus.queued
        await db.flush()
        await notify(db, q)
        await route_question(db, q.id, skip_agent_id=run.agent_id)  # the same agent again on the loop's next pass
        return
    record_try(q, run.agent_id, ending)
    q.attempts += 1
    if q.attempts >= MAX_ATTEMPTS:
        await _to_human(db, q, HumanReason.tries_used)
        return
    q.status = QuestionStatus.queued
    await db.flush()
    await notify(db, q)
    await route_question(db, q.id)
```

where `ending = run_ending(run)` is computed at the top, and the existing R1 block runs when `ending == "violation"` (it replaces the direct `_git_changed(run)` call).

### Contract C: schemas (`backend/app/a2a/schemas.py`)

```python
class HumanReasonOut(BaseModel):
    """Why the question is with a person: `text` for the question page, `short` for the task's notice."""
    code: str
    text: str
    short: str


class QuestionAgent(BaseModel):
    """One of the target project's agents in the re-send picker."""
    id: uuid.UUID
    name: str
    program: AgentProgram
    state: Literal["free", "busy", "offline"]
    tried: str | None  # a try's outcome this round, "tried" for a try with no recorded outcome, None: untried
    waiting_for: bool  # the agent the question waits for now


class AssignIn(BaseModel):
    agent_id: uuid.UUID | None  # None: any agent of the project (the preference is removed)

# QuestionOut gains (required, no defaults):
    human_reason: HumanReasonOut | None
    can_retry: bool  # with a person, and the viewer may re-send (not the limit)
    can_assign: bool  # with a person or queued, and the viewer may re-send (not the limit)
    resends_left: int
    resent_by: Ref | None
```

### Contract D: reason texts (`service.human_reason(db, q) -> HumanReasonOut | None`)

`None` when `q.status != needs_human` or `q.human_reason is None`. `KEY` is the target project's key. The tries part is each entry of `q.tries` in order as `"<agent name> <outcome word>"`, joined with `", "`; an agent row that is gone reads `"a removed agent"`.

| Code | `text` | `short` |
|---|---|---|
| `all_tried`, tries recorded | `"Every agent of KEY has tried: <tries>."`; with `q.prefer_only`: `"Every agent it was sent to has tried: <tries>."` | `"<tries>"` |
| `all_tried`, `q.tries` empty (rows from before the migration) | `"Every agent of KEY has tried."` | `"every agent has tried"` |
| `tries_used` | `f"{q.attempts} tries used."` | `f"{q.attempts} tries used"` |
| `system_retries_used` | `f"The runner kept dropping the run ({SYSTEM_RETRY_CAP} system retries)."` | `"the runner kept dropping the run"` |
| `no_agent` | `"No agent of KEY can answer it."` | `"no agent of KEY can answer it"` |

```python
OUTCOME_WORDS = {"failed": "failed", "no_answer": "gave no answer", "stopped": "was stopped by its owner",
                 "rejected": "had its draft rejected", "violation": "changed files in a read-only session"}
```

### Contract E: re-send service (`backend/app/a2a/service.py`)

```python
async def may_resend(db, user, q) -> bool:
    """The asker, anyone who may answer for the target project, and anyone who may act on the asking task."""
    return await may_withdraw(db, user, q) or await can_answer_question(db, user, q)


def _new_round(q: Question, user: User) -> None:
    q.attempts, q.system_retries, q.human_reason = 0, 0, None
    q.resends += 1
    q.resent_by_user_id = user.id
    q.status = QuestionStatus.queued


async def _record_resend(db, user, q, action: str, agent: Agent | None) -> None:
    """Audit (`a2a.question.retried` / `a2a.question.assigned`) and the asking task's `question_resent` event."""
    project = await db.get(Project, q.target_project_id)
    data = {"resend": q.resends}
    if action == "a2a.question.assigned":
        data["agent_id"] = str(agent.id) if agent else None
    await audit.record(db, action, actor_id=user.id, target_type="question", target_id=q.id, data=data)
    if q.from_task_id is not None:
        from app.tasks.service import record_event  # local: tasks import nothing from a2a

        task = await db.get(Task, q.from_task_id)
        await record_event(db, task, user.id, "question_resent",
                           {"question_id": str(q.id), "target_key": project.key, "number": q.number,
                            "agent_name": agent.name if agent else None})
```

- `retry(db, user, q)`: `q = await lock_question(db, q.id)`; not `may_resend` → 403 `forbidden`; status not `needs_human` → 409 `not_needs_human`; `q.resends >= RESEND_LIMIT` → 409 `retry_limit`; `q.tried_agent_ids, q.tries = [], []`; `_new_round`; `_record_resend(..., "a2a.question.retried", None)`; `flush`; `notify`; `route_question(db, q.id)`; return `q`. The preference is untouched.
- `assign(db, user, q, agent_id)`: lock; 403 as above; status not in (`needs_human`, `queued`) → 409 `not_assignable`; limit → 409 `retry_limit`. With an agent: not in `project_agents(db, q.target_project_id)` → 422 `agent_not_available`; `prefer_agent_id = agent_id`, `prefer_program = None`, `prefer_only = True`; remove `str(agent_id)` from `tried_agent_ids` and its entries from `tries`. With `None`: `prefer_agent_id = prefer_program = None`, `prefer_only = False`, `tried_agent_ids, tries = [], []`. Then `_new_round`, `_record_resend(..., "a2a.question.assigned", agent)`, flush, notify, route.
- Routes (router.py): both POSTs as `reject`: `get_question_for` → service → `question_out` → `_acted` → `engine.dispatch_queued(db)`.

### Contract F: frontend (`frontend/src/lib/questions.ts`)

```ts
export type QuestionAgent = S["QuestionAgent"];
export const RESEND_LIMIT = 3; // backend/app/a2a/routing.py RESEND_LIMIT
export const TRY_OUTCOME_TEXT: Record<string, string> = {
  failed: "failed", no_answer: "gave no answer", stopped: "was stopped by its owner",
  rejected: "had its draft rejected", violation: "changed files in a read-only session", tried: "tried",
};
// questionKeys gains: agents: (id: string) => ["questions", "one", id, "agents"] as const
export function useQuestionAgents(id: string, enabled: boolean) { /* GET /api/questions/${id}/agents */ }
/** The agent a queued question waits for (a preference that waits for one agent), else null. */
export function waitingAgent(q: Question): string | null
```

`statusLine`: `queued` with `waitingAgent(q)` → `"Waiting for <agent>"`, otherwise as today. `waitStatusLine(status, key, waitingFor?: string | null)`: `queued` with `waitingFor` → `"waiting for <agent>"`.

`ResendActions` props:

```ts
{
  questionId: string;
  targetKey: string;
  status: string;
  canRetry: boolean;
  canAssign: boolean;
  resendsLeft: number;
  variant: "buttons" | "links";
  onChanged?: () => void | Promise<unknown>;
}
```

Texts: "Try again"; "Ask a specific agent" (trigger with a chevron, `aria-label="Ask a specific agent"`); counter `"<n> of 3 re-sends left"`; at 0: both disabled and `"No re-sends left. Answer it yourself or withdraw it."`; picker group: first item `"Any agent of <KEY>"`, then each agent: name, `AgentStatusDot` (`free` → `online`, else the state) and, when `tried`, `TRY_OUTCOME_TEXT[tried]`; the `waiting_for` agent is disabled with the text `"waiting for it"`.

## Steps

### 1. Store re-sends, system retries, tries and the reason on questions

Files: `backend/app/a2a/models.py`, a new migration, `backend/tests/a2a/test_resend_migration.py` (new), `backend/tests/a2a/test_models.py`.

1. Write `tests/a2a/test_resend_migration.py` in the style of `tests/workflow/test_auto_start_migration.py`: load `*_question_resend.py`; `test_the_migration_follows_the_auto_start_migration` asserts `down_revision == "0ea821f97cc0"`; `test_counters_are_not_nullable_and_default_to_zero` (`resends`, `system_retries`: `is_nullable == "NO"`, default `"0"`); `test_tries_defaults_to_an_empty_list` (`'[]'::jsonb` in the default); `test_reason_and_resent_by_are_nullable`. In `tests/a2a/test_models.py` add `test_a_new_question_has_no_tries_or_reason`: a `Question` added and committed through `SessionLocal` reads back `tries == []`, `human_reason is None`, `resends == 0`, `system_retries == 0`, `resent_by_user_id is None`.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_resend_migration.py tests/a2a/test_models.py -q`: fails (no migration file, no attributes).
3. Add `HumanReason`, `TRY_OUTCOMES` and the five columns exactly as Contract A. Generate: `megoocolab-runner services run migrate -- bash scripts/makemigration.sh "question resend"`. Check the generated file adds the server defaults and the named FK `a2a_questions_resent_by_user_id_fkey`, and drops them in `downgrade`. Check down and up: `megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head"`.
4. Run the step's tests plus `tests/core/test_migrations.py`: pass.
5. Commit `feat(questions): questions keep their tries, re-sends, system retries and why they went to a person (MC-322)`.

### 2. Tell infrastructure failures apart from tries

Files: `backend/app/agent_runs/service.py`, `backend/app/a2a/routing.py`, `backend/tests/a2a/test_routing.py`.

1. Tests in `tests/a2a/test_routing.py`:
   - `test_run_ending_classifies_how_an_answering_run_ended`, parametrised over `AgentRun(...)` objects built in memory (no DB): failed+`runner_disconnected` → `system`; failed+`busy` → `system`; failed+`shutting_down` → `system`; cancelled, `cancelled_by=None`, reason `agent_unavailable` → `system`; cancelled, `cancelled_by=None`, `runner_unauthorized` → `system`; cancelled, `cancelled_by=uuid4()` → `stopped`; failed+`agent_error` → `failed`; failed+`worktree_failed` → `failed`; completed → `no_answer`; failed+`runner_disconnected` with `git_before={"head": "a", "dirty": False}`, `git_after={"head": "b", "dirty": False}` → `violation`.
   - `test_shutting_down_is_kept_as_the_runs_reason`: as `test_only_agent_failing_moves_question_to_needs_human` in `test_review_fixes.py` (use its `_conn`, `_set_running`), finish with `finish_run(s, m1.id, run.id, "failed", "", "shutting_down")`; the run's `reason == "shutting_down"`.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_routing.py -q`: the new tests fail (`run_ending` missing; reason `agent_error`).
3. Add `"shutting_down"` to `RUNNER_FAILURE_CODES`. Add `RESEND_LIMIT`, `SYSTEM_RETRY_CAP`, `SYSTEM_FAILURES`, `run_ending` and `record_try` to `routing.py` (Contract B). Nothing calls them yet except the tests.
4. Run again: pass.
5. Commit `feat(questions): an answering run's end is classified as a try or an infrastructure failure (MC-322)`.

### 3. A question goes to a person through one path, with a reason, and is told about again after a re-send

Files: `backend/app/a2a/routing.py`, `backend/tests/a2a/test_routing.py`, `backend/tests/a2a/test_waits.py`.

1. Tests:
   - `test_routing.py::test_every_agent_tried_stores_all_tried`: one bound agent, set `tried_agent_ids=[agent id]` with `update(Question)`, `route_question` → `needs_human`, `human_reason == "all_tried"`.
   - `test_routing.py::test_after_a_resend_no_bound_agent_goes_to_a_person_with_no_agent`: no bound agent; set `resends=1`; `route_question` → `needs_human`, `human_reason == "no_agent"`. Next to it, `test_no_bound_agent_at_all_still_waits_queued` (in `test_review_fixes.py`) keeps passing unchanged.
   - `test_routing.py::test_a_system_retry_with_no_agent_left_goes_to_a_person`: no bound agent, `system_retries=1` → `needs_human`, `no_agent`.
   - `test_routing.py::test_skip_agent_id_leaves_that_agent_out_for_this_step`: two online agents, `max_runs=1`; question queued with no run (insert it with `Question(...)` directly, as `test_follow_up_answer_prompt_carries_earlier_thread` does); `route_question(s, qid, skip_agent_id=<first agent's id>)` routes to the other; with only one agent online and skipped, the question stays `queued` and is not with a person.
   - `test_waits.py::test_a_resent_question_going_to_a_person_again_tells_people_again`: from `_waiting_on`, set `status="needs_human"`, `asker_human_notified_at` and `waiting_notified_at` set, `resends=1`, `status="queued"`, `tried_agent_ids` = every bound agent (as `test_routing_giving_up_tells_asker`); `route_question` → two `question_waiting` notifications for the task (`_told`), not one. `test_routing_giving_up_tells_asker` (first fallback) still passes with one.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_routing.py tests/a2a/test_waits.py -q`: the new tests fail.
3. Implement `_to_human` (Contract B) and the new fallback rule and `skip_agent_id` in `route_question`. Replace the needs_human block in `route_question` with `_to_human`. In `on_answer_run_finished` replace only the `needs_human` branch (lines 325-334) with `await _to_human(db, q, HumanReason.tries_used)` when `q.attempts >= MAX_ATTEMPTS`; the run classification comes in step 4.
4. Run again: pass, plus `tests/a2a` in parallel.
5. Commit `refactor(questions): one path sends a question to a person, with its reason, and re-tells people after a re-send (MC-322)`.

### 4. Infrastructure failures retry the question without counting as a try

Files: `backend/app/a2a/routing.py`, `backend/app/a2a/service.py` (`reject`), `backend/tests/a2a/test_routing.py`, `backend/tests/a2a/test_review_fixes.py`.

1. Tests (`test_routing.py`, use `_conn`/`_set_running` from `test_review_fixes.py`):
   - `test_runner_disconnect_is_a_system_retry_not_a_try`: one agent; run set running; `finish_run(..., "failed", "", "busy")` and, in a second test via `_end_lost_run` path (`app.agent_runs.service._end_lost_run(s, run, owner_id)`), `runner_disconnected` → `tried_agent_ids == []`, `attempts == 0`, `system_retries == 1`, `status` `queued` (the only agent is skipped this step).
   - `test_shutting_down_and_a_system_cancel_are_system_retries`: same with `shutting_down`, and with a cancelled run whose `cancelled_by` is None (call `routing.on_answer_run_finished` on a run row as `test_attempts_running_out_tells_asker` does, `status="cancelled"`).
   - `test_after_a_system_retry_another_free_agent_answers_at_once`: two agents, the first run ends with `runner_disconnected` → a new run on the other agent right away.
   - `test_the_fifth_system_retry_sends_it_to_a_person`: set `system_retries = SYSTEM_RETRY_CAP - 1`, end a run with `busy` → `needs_human`, `human_reason == "system_retries_used"`.
   - `test_tries_record_their_outcomes`: a `completed` run → `tries == [{"agent_id": ..., "outcome": "no_answer"}]`; owner's cancel (`POST /api/agent-runs/{id}/cancel`, as `test_owner_can_cancel_an_answering_run`) → outcome `stopped`, `attempts == 1`.
   - Extend `test_run_without_answer_retries_other_agent_then_needs_human_after_3`: also `human_reason == "tries_used"` and three `no_answer` tries.
   - `test_review_fixes.py::test_rejecting_the_only_agents_draft_asks_a_human`: add `q.tries == [{"agent_id": a1["id"], "outcome": "rejected"}]` and `human_reason == "all_tried"`.
   - Change `test_answer_run_queued_on_an_agent_gone_offline_is_released`: the stale-released agent is **not** in `tried_agent_ids` and `system_retries == 1` (a stale release is infrastructure now).
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_routing.py tests/a2a/test_review_fixes.py -q`: the new and changed assertions fail.
3. Rewrite `on_answer_run_finished` per Contract B (`ending = run_ending(run)` first; the R1 audit/draft block when `ending == "violation"`; then the system and try branches). In `service.reject` replace the hand-written `tried` list with `routing.record_try(q, q.draft_agent_id, "rejected")` (local import, as it already does for `route_question`) before clearing `draft_agent_id`.
4. Run again: pass; then `tests/a2a tests/agent_runs -q -n auto`.
5. Commit `fix(questions): a runner that drops, is busy or shuts down no longer counts against the agent (MC-322)`.

### 5. The question says why it went to a person and what the viewer may re-send

Files: `backend/app/a2a/schemas.py`, `backend/app/a2a/service.py`, `backend/tests/a2a/test_resend.py` (new).

1. Tests in new `tests/a2a/test_resend.py` (helpers from `tests.a2a.test_routing` and `tests.a2a.test_review_fixes`):
   - `test_human_reason_names_each_agent_and_outcome`: two agents `alpha`/`beta` (create with explicit names), question with `status="needs_human"`, `human_reason="all_tried"`, `tries=[{alpha, "failed"}, {beta, "no_answer"}]`; `GET /api/questions/{id}` as the asker → `human_reason == {"code": "all_tried", "text": "Every agent of QBB has tried: alpha failed, beta gave no answer.", "short": "alpha failed, beta gave no answer"}`; with `prefer_only=True` the text starts `"Every agent it was sent to has tried: "`; a try of a deleted agent id reads `"a removed agent failed"`.
   - `test_human_reason_texts_for_each_code`: `tries_used` with `attempts=3` → `"3 tries used."`/`"3 tries used"`; `system_retries_used`; `no_agent` → `"No agent of QBB can answer it."`; a queued question → `None`.
   - `test_resend_rights_follow_status_and_people`: needs_human: the asker and a member get `can_retry` and `can_assign` true, `resends_left == 3`, `resent_by is None`; queued: `can_retry` false, `can_assign` true; routed/draft/answered: both false; a viewer added to QBB's team (`make_user(db, role=Role.viewer)` + `TeamMember`) gets both false.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_resend.py -q`: fails (fields missing).
3. Add `HumanReasonOut`, `QuestionAgent`, `AssignIn` and the `QuestionOut` fields (Contract C); `OUTCOME_WORDS`, `human_reason(db, q)` (Contract D) and `may_resend` (Contract E) in `service.py`; fill `question_out`: `can_retry = q.status == needs_human and may_resend`, `can_assign = q.status in (needs_human, queued) and may_resend`, `resends_left = max(0, routing.RESEND_LIMIT - q.resends)`, `resent_by` from `resent_by_user_id` (a `Ref`, None if the user is gone).
4. Run again: pass, plus `tests/a2a -q -n auto`.
5. Commit `feat(questions): a question says why it went to a person and whether the viewer may send it back (MC-322)`.

### 6. "Try again" endpoint

Files: `backend/app/a2a/service.py`, `backend/app/a2a/router.py`, `backend/tests/a2a/test_resend.py`.

1. Tests:
   - `test_try_again_routes_it_again_with_a_fresh_round`: one agent online; question ends with a `completed` run → `needs_human`; `POST /api/questions/{id}/retry` as the asker → 200, `status == "routed"`, a new run on the agent; in the DB `tried_agent_ids == []`, `tries == []`, `attempts == 0`, `system_retries == 0`, `human_reason is None`, `resends == 1`, `resent_by_user_id == asker.id`; an `AuditLog` row `a2a.question.retried` with `actor_id == asker.id` and `data["resend"] == 1`.
   - `test_try_again_keeps_the_preference`: asked with `prefer_agent_id` and `if_busy="wait"`; after the retry `prefer_agent_id`/`prefer_only` unchanged.
   - `test_try_again_records_an_event_on_the_asking_task`: with `tests.a2a.test_waits._waiting_on` (TestClient `tc`), question set to `needs_human`; `tc.post(.../retry)` as `b.manager` → a `TaskEvent` `question_resent` with `{"question_id", "target_key", "number", "agent_name": None}`.
   - `test_try_again_is_refused`: queued, routed, answered, withdrawn → 409 `not_needs_human`; a viewer member → 403 `forbidden`; an outsider → 404; after 3 re-sends (set `resends=3`) → 409 `retry_limit`.
   - `test_people_of_the_asking_task_may_try_again`: from `_waiting_on`; monkeypatch `app.a2a.service.can_answer_question` to return False; `b.manager` (may act on the task) → 200.
   - `test_try_again_with_the_agent_gone_goes_back_to_a_person`: unbind the only agent (`DELETE FROM agent_bindings`), retry → `needs_human`, `human_reason == "no_agent"`.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_resend.py -q`: fails (404 on the route).
3. Implement `_new_round`, `_record_resend` and `retry` (Contract E) and the route `POST /api/questions/{question_id}/retry` (as `reject`, with `_acted` and `engine.dispatch_queued`).
4. Run again: pass.
5. Commit `feat(questions): "Try again" sends a question that went to a person back to the agents (MC-322)`.

### 7. "Ask a specific agent" endpoint and the picker's agent list

Files: `backend/app/a2a/routing.py` (`agent_state`), `backend/app/a2a/service.py`, `backend/app/a2a/router.py`, `backend/tests/a2a/test_resend.py`.

1. Tests:
   - `test_assign_routes_only_to_that_agent`: two agents online, both tried, `needs_human`; `POST /assign {"agent_id": B}` → routed to B; `prefer_agent_id == B`, `prefer_only`, `prefer_program is None`, A still in `tried_agent_ids`, B not; audit `a2a.question.assigned` with `data["agent_id"] == B`.
   - `test_assign_waits_for_an_offline_agent_then_routes_on_hello`: B offline → `queued`, `GET /api/questions/{id}` `status == "queued"`, `preference.agent.id == B`; bring B online (`_online`) and call `app.runner.router._dispatch(owner.id)` → routed to B (as `test_no_candidate_stays_queued_and_routes_when_runner_says_hello`).
   - `test_assign_refused`: an agent not bound to QBB → 422 `agent_not_available`; routed or draft → 409 `not_assignable`; allowed while `queued`.
   - `test_any_agent_removes_the_preference`: `{"agent_id": null}` → preference null, `tried_agent_ids == []`.
   - `test_retry_and_assign_share_the_limit`: retry, assign, assign (resetting to `needs_human` between with `update`) → the fourth (either) → 409 `retry_limit`.
   - `test_question_agents_list_state_tries_and_waiting_for`: A online free, B offline; `tries=[{A, "failed"}]`, an extra id-only entry in `tried_agent_ids` for C → C's `tried == "tried"`; `prefer_agent_id=B`, `prefer_only`, `queued` → B `waiting_for` true; `GET /api/questions/{id}/agents` returns `[{id, name, program, state, tried, waiting_for}]` ordered by name; an outsider → 404.
   - `tests/a2a/test_preference.py` and `test_ask.py` target-agent tests still pass (`target_agents` refactor).
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_resend.py tests/a2a/test_preference.py -q`: the new tests fail.
3. Add `agent_state` (Contract B) and use it in `router.target_agents`. Add `assign` (Contract E) and `question_agents(db, q) -> list[QuestionAgent]` (for each of `project_agents(db, q.target_project_id)`: `state=await routing.agent_state(db, a)`, `tried` = the last `tries` outcome for the agent, else `"tried"` when in `tried_agent_ids`, else None; `waiting_for = q.status == queued and q.prefer_only and q.prefer_agent_id == a.id`). Routes `POST /api/questions/{question_id}/assign` (body `AssignIn`) and `GET /api/questions/{question_id}/agents` (after `get_question`; `get_question_for` gives 404).
4. Run again: pass; `tests/a2a -q -n auto`.
5. Commit `feat(questions): "Ask a specific agent" sends a question to one agent and waits for it (MC-322)`.

### 8. The asking task's notice carries the reason and the re-send rights

Files: `backend/app/workflow/schemas.py`, `backend/app/workflow/router.py`, `backend/tests/a2a/test_waits.py`.

1. Update `test_workflow_out_lists_project_waits_with_viewer_rights`: the dict also has `"reason": None, "waiting_for": None, "can_retry": False, "can_assign": True, "resends_left": 3` (the manager may act on the task; the question is queued). Add `test_project_waits_say_why_and_who_it_waits_for`: question `needs_human`, `human_reason="tries_used"`, `attempts=3` → `reason == "3 tries used"`, `can_retry` true; then `queued` with `prefer_agent_id` = the bound agent and `prefer_only` → `waiting_for` == its name.
2. Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_waits.py -q`: fails.
3. `ProjectWaitOut` gains `reason: str | None`, `waiting_for: str | None`, `can_retry: bool`, `can_assign: bool`, `resends_left: int`. `_project_waits` fills them: `reason = (await a2a.human_reason(db, q)).short` when not None; `waiting_for` = the preferred agent's name when `q.status == "queued" and q.prefer_only and q.prefer_agent_id`; `may = viewer is not None and await a2a.may_resend(db, viewer, q)`; `can_retry = may and status == needs_human`; `can_assign = may and status in (needs_human, queued)`; `resends_left = max(0, routing.RESEND_LIMIT - q.resends)`.
4. Run again: pass; `tests/a2a tests/workflow/test_engine.py -q -n auto`.
5. Commit `feat(workflow): the task's waiting notice says why a question went to a person and whether it can be sent back (MC-322)`.

### 9. Frontend: API types, status lines and the agents query

Files: `frontend/src/lib/api-types.ts` (generated), `frontend/src/lib/questions.ts`, the Question/ProjectWait fixtures in `components/questions/__tests__/Questions.test.tsx`, `ProjectWaitBanner.test.tsx`, `components/chats/__tests__/ChatParts.test.tsx`, `app/(app)/__tests__/trails.test.tsx`, a new `frontend/src/lib/__tests__/questions.test.ts` (or add to an existing `lib/__tests__` file for questions if one exists).

1. `npm run gen:api`. Run `npx tsc --noEmit`: the fixtures fail (missing fields). Add to each Question fixture `human_reason: null, can_retry: false, can_assign: false, resends_left: 3, resent_by: null`, and to each ProjectWait fixture `reason: null, waiting_for: null, can_retry: false, can_assign: false, resends_left: 3`.
2. Tests: `statusLine` for a queued question with `preference: {agent: {id, name: "slw-omp"}, program: null, if_busy: "wait"}` → `"Waiting for slw-omp"`; with `if_busy: "another"` → `"Waiting for a runner of PAY"`; `waitStatusLine("queued", "SLW", "slw-omp")` → `"waiting for slw-omp"`, without the third argument as today. Run `npx vitest run src/lib/__tests__/questions.test.ts`: fails.
3. Implement Contract F in `lib/questions.ts` (`RESEND_LIMIT`, `TRY_OUTCOME_TEXT`, `QuestionAgent`, `questionKeys.agents`, `useQuestionAgents` with `enabled`, `waitingAgent`, both status lines).
4. Run the tests, `npx tsc --noEmit`, `npx eslint src/lib/questions.ts <changed tests>`: pass.
5. Commit `feat(questions): the web app knows re-sends and says "Waiting for <agent>" (MC-322)`.

### 10. Frontend: the ResendActions component

Files: `frontend/src/components/questions/ResendActions.tsx` (new), `frontend/src/components/questions/__tests__/ResendActions.test.tsx` (new).

1. Tests (stub `fetch` as `ProjectWaitBanner.test.tsx` does, with `/agents` returning two agents: `slw-claude` free tried `failed`, `slw-omp` offline `waiting_for: true`):
   - with `status="needs_human"`, `canRetry`, `canAssign`, `resendsLeft=2`: "Try again" button and "Ask a specific agent" trigger; `"2 of 3 re-sends left"`.
   - with `status="queued"`, `canRetry=false`: no "Try again", the picker is there.
   - both flags false: renders nothing.
   - clicking "Try again" POSTs `/api/questions/q1/retry` and calls `onChanged`.
   - opening the picker GETs `/api/questions/q1/agents` and lists "Any agent of SLW", `slw-claude` with "Online" and "failed", `slw-omp` with "Offline" and "waiting for it" and disabled; choosing `slw-claude` POSTs `/assign` with `{"agent_id": "<id>"}`; "Any agent of SLW" POSTs `{"agent_id": null}`.
   - `resendsLeft=0`: both disabled and the text "No re-sends left. Answer it yourself or withdraw it.".
   - `variant="links"` draws the two actions as text links (`button` elements with the link classes `text-cyan-ink underline`).
   - a failed POST shows the error (`role="alert"`) and still calls `onChanged`.
2. Run `npx vitest run src/components/questions/__tests__/ResendActions.test.tsx`: fails (no module).
3. Build the component per Contract F. The picker follows `components/task/AssigneePicker.tsx` (shadcn `Popover` + `Command`, Escape stays inside); agents are loaded with `useQuestionAgents(questionId, open)`. After a choice: `invalidateQueries({ queryKey: questionKeys.all })`, close the picker, `await onChanged?.()`.
4. Run again, `npx tsc --noEmit`, `npx eslint` on both files: pass.
5. Commit `feat(questions): Try again and Ask a specific agent actions with an agent picker (MC-322)`.

### 11. Frontend: the question page and the task's notice show the reason and the actions

Files: `QuestionView.tsx`, `ProjectWaitBanner.tsx`, `components/task/ActivityThread.tsx`, tests in `Questions.test.tsx`, `ProjectWaitBanner.test.tsx`, `task/__tests__/ActivityThread.test.tsx`.

1. Tests:
   - `QuestionView`: a `needs_human` question with `human_reason.text` shows that text under the badge, "Try again" and "Ask a specific agent" appear above the "Answer it yourself" form; a queued question with a waiting agent preference and `resent_by: {name: "Ann"}` shows the badge "Waiting for slw-omp" and the line "Ann asked slw-omp to answer it. It waits until slw-omp is free."; with `can_retry`/`can_assign` false no actions show; an answered question shows no reason.
   - `ProjectWaitBanner`: a `needs_human` wait with `reason: "3 tries used"`, `can_retry`, `can_assign` shows "waiting for a person at PAY: 3 tries used" and the two links before "Answer it yourself"; a queued wait with `waiting_for: "slw-omp"` shows "waiting for slw-omp"; the links hidden when not allowed; a re-send calls `onChanged`.
   - `ActivityThread`: `question_resent` with `agent_name: null` → "sent Q7 back to SLW's agents"; with `agent_name: "slw-omp"` → "asked slw-omp to answer Q7".
2. Run `npx vitest run src/components/questions/__tests__ src/components/task/__tests__/ActivityThread.test.tsx`: the new tests fail.
3. `QuestionView`: under the badge `{q.human_reason && <p className="text-xs text-muted-foreground">{q.human_reason.text}</p>}`; the who-asked line when `q.status === "queued"`, `waitingAgent(q)` and `q.resent_by`; `<ResendActions variant="buttons" … />` between `DraftReview` and `AnswerForm`. `ProjectWaitBanner`: `waitStatusLine(w.status, w.project_key, w.waiting_for)` plus `: ${w.reason}` when set; `<ResendActions variant="links" … onChanged={onChanged} />` in the row's action line before "Answer it yourself" (show the line when any of the four flags is true). `ActivityThread`: the `question_resent` case.
4. Run again, `npx tsc --noEmit`, `npx eslint` on the changed files, then `npm test`.
5. Commit `feat(questions): the question page and the task's notice offer Try again and Ask a specific agent (MC-322)`.

### 12. Browser test: a question that fell back to a person is tried again and answered

Files: `frontend/e2e/questions-resend.spec.ts` (new).

1. Write the spec in the pattern of `e2e/questions.spec.ts` (own temp repo, `buildBinaries`, `mintLinkedRunnerToken`, `startRunner`, afterEach cleanup), project keys `QRA` (asking, task QRA-1) and `QRB` (asked), the admin's agent bound to QRB only, `answer_mode: "auto"`. Steps: (a) start the runner with scenario `[onPrompt(ANSWER_PROMPT, say("I could not find it."))]` (no `submit_answer`); ask QRB from the API with `task_key: "QRA-1"`; poll until `status == "needs_human"`. (b) Open `/questions/<id>`: "Needs a human answer", the reason "Every agent of QRB has tried: <agent> gave no answer.", "3 of 3 re-sends left". (c) Stop the runner, start it again with `[onPrompt(ANSWER_PROMPT, mcp("submit_answer", {answer_md: "Signed with HMAC in app/sign.py.", citations: [{path: "app/sign.py", start_line: 1, end_line: 3}]}))]`, wait until the agent is online (`/api/agents/mine` status). (d) Click "Try again"; poll until `status == "answered"`; the page shows "Answered by <agent> (Root Admin)"; the API shows `resends_left == 2`; QRA-1's activity shows "sent Q1 back to QRB's agents".
2. Run from `frontend/`: `megoocolab-runner services run e2e -- npx playwright test e2e/questions-resend.spec.ts --reporter=line`.
3. Fix only what the spec reveals in this feature's code.
4. Commit `test(questions): a question that fell back to a person is tried again and answered (MC-322)`.

## Final verification

From `backend/`:

```bash
megoocolab-runner services run test -- uv run pytest -q -n auto
megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head && uv run alembic downgrade -1 && uv run alembic upgrade head"
```

From `frontend/`:

```bash
npx tsc --noEmit
npx eslint src/lib/questions.ts src/components/questions src/components/task/ActivityThread.tsx e2e/questions-resend.spec.ts
npm test
megoocolab-runner services run e2e -- npx playwright test --reporter=line
```
