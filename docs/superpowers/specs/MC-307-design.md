# MC-307: Auto-start the next sprint task when one finishes

## Goal
With the project option on, when a task's workflow finishes and its work is merged, the next eligible card in the To-do column of the same active sprint moves to In progress and its agent starts. The option is off by default; with it off nothing changes.

## Terms
- **Finish**: a task's workflow ends by itself and the workflow moves the card to Done (`finish_workflow`). Avoid "done" or "completed" for this; a person dragging a card to Done is not a finish.
- **Merged**: the finished task's commits are in the branch the task started from, or a person said so (Mark merged, or accepting a closed pull request as done).
- **Auto-start rule** (the rule): the check that picks the next task and starts it.
- **Request**: one row saying "run the rule for this finished task". Avoid "job" and "firing".
- **To-do column**: the last `before`-category column in board order (To Do on the default board). Avoid "first before column".
- **Starter**: the person who turned the option on; tasks start on their behalf (`auto_start_by`).
- **Limit**: `auto_start_limit`, the most agent cards in In progress at once.
- **API process / worker process**: the backend that holds the runner connections / the container that runs background jobs.

## Decisions

### Locked decisions

**1. The rule waits for the merge.** The next task starts only once the finished task's work is merged.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Wait for the merge** | good | good | mixed | good |
| Start at every finish | mixed | poor | mixed | good |
| Only if merged at the finish | poor | good | good | good |

- Weakest axis: risk. The rule gets a second entry point (a merge seen after the finish), which could break on its own; when a merge can never be seen, the chain stops, with a note on the task.
- Rejected, start at every finish: after an unmerged pull request or a kept branch, the next task branches from the default branch without the finished task's commits, so back-to-back tasks conflict.
- Rejected, only if merged at the finish: projects with a pull request and no review would never auto-start.

**2. The finish records a request; the API process runs the rule.** This replaces the task's "in the same transaction as the finish".

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Request, started from the API** | good | good | good | good |
| Inside the finish, plus fixes for the worker | good | mixed | mixed | good |
| Inside the finish, as written | poor | poor | poor | good |

- Best or tied on every axis. What it gives up against the task text: the rule runs up to 5 seconds after the finish, in its own transaction. The request itself is written in the finish's transaction, once per task.
- Rejected, inside the finish plus fixes: the worker would need the prompt sections registered a second time and a wake-up message to the API; two places to keep in step.
- Rejected, inside the finish as written: after a merge seen by the worker, the run would wait for an unrelated event and get a poorer prompt.

### Routine choices
- To-do column: the last `before` column (answered). Sprint cards still in Backlog are not started.
- The limit counts stories, tasks and bugs assigned to an agent that sit in a working-category column (answered). Known gap, accepted: a task started with the Start button whose card stayed in To do is not counted.
- One start per finished task. The rule does not fill several free slots at once.
- A checkbox like the card's other options, placed after the "Pull request review" block (mockup v1, accepted as drawn; its "assumed" pills are now decided).
- The starter is set when the option goes from off to on, and cleared when it goes off. Another manager saving an unrelated option does not take it over.
- When the starter cannot use a candidate's agent, or the start is refused for another reason, the rule records a note and tries the next eligible card.
- A finish with no known delivery (a connect-only agent's last step, Keep the branch, a pushed branch with no review, a pull request MegooColab doesn't follow) starts nothing and leaves the "work was not merged" note.
- Limit reached, and the other cases where nothing starts, each leave one line on the finished task (mockup v1). Silent cases: option off, sprints off, task not in a sprint or its sprint not active, project closed, chat rounds.
- The card move is recorded as the workflow's ("Moved to In Progress by the workflow"); the `workflow.started` event carries the starter.
- Turning the option on or off writes an audit entry.

## Verified facts
- `finish_workflow` sets the workflow finished and calls `engine.move_to_category(…, done)`: `backend/app/workflow/finish.py` L282-303.
- When the finish happens (`_move_on`, `finish.py` L476-496; `settle_done`, `backend/app/git/service.py` L264-292): Merge locally and Keep the branch finish right after the finish run reports; a pull request with review Human or Agent finishes when the merge is seen or a person says so; a pull request with review None finishes when the pull request is opened.
- A new task branches from `origin/<default branch>` unless it has its own Branch from: `runner/internal/startbranch/startbranch.go` L100-171. Nothing chains it onto another task's branch.
- Pull requests are still read after the finish: `git.pr_poll` takes every open, connected pull request (`backend/app/git/jobs.py` L35-43), and `apply_status` runs for them (`git/service.py` L147-181).
- A merge seen by the poll or a webhook reaches `finish_workflow` in the worker process (`git/jobs.py`; the webhook only queues `git.pr_refresh`, `git/router.py` L245-246).
- The worker cannot send runs: the runner registry lives in the API process (`backend/app/runner/registry.py`), `dispatch_pending` loops over its connections (`backend/app/agent_runs/service.py` L561-575), and nothing sweeps queued runs.
- The "Other projects", chat and trigger prompt sections are registered only in the API (`backend/app/main.py` L165-169). The worker queues no run today.
- Triggers use the pattern chosen here: `emit` writes rows in the event's transaction (`backend/app/triggers/emit.py`), `trigger_loop` in the API starts them every 5 seconds and calls `dispatch_queued` (`backend/app/triggers/fire.py` L123-147, started in `main.py` L135-139).
- The API runs as one process (`backend/Dockerfile`, `--workers 1`).
- Default board: Backlog and To Do are both `before`, in that order (`backend/app/projects/models.py` L42-48); `first_before_column` returns Backlog (`backend/app/tasks/service.py` L340-348).
- `on_board()` only excludes chat rounds (`backend/app/tasks/visibility.py`); `engine.start` never moves the card (`backend/app/workflow/engine.py` L609-646); plan subtasks stay in the first `before` column until their step is done (`backend/app/workflow/build.py` L312-327).
- `board.before_move` starts an idle or missing workflow when a card with an agent enters a working column, as the given user (`backend/app/workflow/board.py` L20-47); `_usable_agent` raises `cannot_use_agent` or `agent_not_bound` (`engine.py` L198-208).
- A `blocks` link's source blocks its target (`backend/app/tasks/service.py` L305-309).
- One active sprint per project (`backend/app/sprints/service.py` L69-83).
- Project settings: model `projects/models.py` L57-75, schemas `projects/schemas.py` L22-51, `project_out` in `projects/service.py`, PATCH in `projects/router.py` L117-149 (managers only, `_managed`).
- Frontend types are generated: `npm run gen:api` writes `frontend/src/lib/api-types.ts` (`frontend/package.json` L11). Event texts: `describeWorkflowEvent` and `STANDALONE` in `frontend/src/components/task/ActivityThread.tsx` L285-420.
- Per-key advisory locks are already used (`backend/app/a2a/service.py` L197).

## Architecture
A new module, `backend/app/workflow/auto_start.py`, with three small entry points. Nothing else knows the rule.

1. **`request(db, wf, task, merged)`**, called at the end of `finish_workflow`. It does nothing for a chat round, a non-workflow type, or a project with the option off. Otherwise it decides one of three things and writes it in the finish's transaction, inside a savepoint with a logged `except` (as `triggers/emit._emit` does), so it can never undo the finish:
   - merged → a request in state `pending`;
   - a followed pull request that is still open, with no review → a request in state `waiting_merge` and the note "Waiting for the pull request to merge…";
   - not merged and never will be seen → the note "work was not merged", no request.

   "Merged" is: the caller says so (`finish_workflow` gets a keyword `merged`, passed as true by `settle_done`, `mark_merged` and `_accept_pr_closed`), or the finish outcome is a local merge, or every expected tracked pull request is already `merged`.
2. **`on_merged(db, wf, task)`**, called from `git/service.apply_status` when a pull request of a **finished** workflow turns `merged`. When every expected pull request is merged and the task has a `waiting_merge` request, it becomes `pending`. Same savepoint and `except`.
3. **`tick()` and `auto_start_loop(stop)`**, started in the API's lifespan beside `trigger_loop`, every 5 seconds. Each pending request is handled in its own transaction (`FOR UPDATE SKIP LOCKED`), then `engine.dispatch_queued(db)`:
   1. Re-check: project active, option on, sprints on, a starter who exists and is active, the finished task's sprint active. A silent case just closes the request.
   2. Take a per-project transaction advisory lock, so two finishes of one project count one after the other.
   3. Count the agent cards in working columns; at the limit or above → note, close.
   4. List the candidates: cards in the To-do column, in board order (`position`, `number`), same sprint, on the board, type story, task or bug, assigned to an agent, with no workflow or an idle one, and no `blocks` link from a task whose column is not `done`.
   5. For each candidate, in a savepoint: lock it, check it again, call `board.before_move(db, starter, task, working_column)`, then `engine.move_to_category(db, task, working)`. A refusal (`HTTPException`) rolls the savepoint back, records "Couldn't start <KEY>" on the finished task and goes to the next card.
   6. On the first success, record both events and close the request. With no success, record "No task to start next in <sprint>".

   An unexpected error rolls the transaction back, is logged, and the request is closed as `failed` in a fresh transaction: it is never retried.

Other files touched: `finish.py` (the call and the `merged` keyword), `git/service.py` (`mark_merged` callers and the `on_merged` call), `main.py` (the loop), `projects/*` (the option), and the frontend files below.

## Data and interfaces
One migration (`backend/scripts/makemigration.sh`, single head, up/down/up):
- `projects.auto_start_next` bool, not null, default false.
- `projects.auto_start_limit` int, not null, default 1, check 1 to 10.
- `projects.auto_start_by` user id, nullable, `ON DELETE SET NULL`.
- New table `auto_start_requests`: `task_id` (primary key, cascade), `project_id` (cascade, indexed), `state` (`waiting_merge`, `pending`, `done`, `failed`), `created_at`, `handled_at`. The primary key makes it once per task; an index covers `state = 'pending'`.

API:
- `ProjectPatch`: `auto_start_next: bool | None`, `auto_start_limit: int | None` (1 to 10, else 422).
- `ProjectOut`: `auto_start_next`, `auto_start_limit`, `auto_start_by`, `auto_start_by_name`.
- `update_project` sets `auto_start_by` to the caller on off→on, clears it on on→off, and writes the audit entry `project.auto_start_changed`.
- `npm run gen:api` regenerates `api-types.ts`.

Task events (data in brackets):
- `auto_start.started` on the started task [`after`: key] → "Started automatically after MC-12 finished".
- `auto_start.started_next` on the finished task [`key`] → "Started MC-13 next".
- `auto_start.waiting_merge` → "Waiting for the pull request to merge before starting the next task".
- `auto_start.nothing` [`reason`: `none_eligible` with `sprint`, `limit` with `count` and `limit`, `not_merged`, `no_starter`, `no_column`] → "No task to start next in Sprint 14", "Nothing started next: 1 agent task is already in progress (limit 1)", "Nothing started next: this task's work was not merged", and a plain "Nothing started next" for the rest.
- `auto_start.skipped` [`key`, `reason`, `by`] → "Couldn't start MC-14: <name> can no longer use its agent" (other reasons: "Couldn't start MC-14").

Frontend:
- `WorkflowSettings.tsx`: the checkbox, the number field (shown when on), the explanation, the "on behalf of" line, the note that follows the finishing option and review, the disabled state with "Needs sprints", and the member's read-only line. Texts go in `frontend/src/lib/workflow.ts`.
- `ActivityThread.tsx`: the five event kinds, added to `STANDALONE`.
- `frontend/src/components/project/__tests__/fixture.ts`: the new fields.

## Error handling and edge cases
- Starter deleted (`auto_start_by` null) or deactivated: nothing starts, reason `no_starter`.
- Starter no longer a manager, admin or the agent's owner: that card is skipped with the note; a card whose agent they own can still start.
- No working column on the board: reason `no_column`.
- The option turned off, the sprint completed, or the project closed between the finish and the tick: the request closes silently.
- A pull request closed without merging after the finish: the request stays `waiting_merge` and nothing starts.
- A pull request merged before its first read: the request starts as `waiting_merge` and the queued refresh turns it `pending`.
- A production fix with a back-merge pull request: both must be merged.
- The candidate's agent is busy: the run queues under the existing run limits.
- Two tasks finishing together: the advisory lock makes the second count see the first's result.
- A blocker in another project counts by its own column's category.

## Testing
Backend, new `backend/tests/workflow/test_auto_start.py`, reusing `_board`, `_to_finish`, `_report`, `_finish` and `_patch_project` from `test_engine.py` and `test_review_done.py`, and calling `auto_start.tick()` directly:
- option off → no request, nothing moves;
- on, local merge, one eligible card → it moves to the working column, its workflow starts with the starter as `requested_by`, both events recorded;
- board order respected; the To-do column is the last `before` column, a sprint card in Backlog is not taken;
- skipped: other sprints, no sprint, no agent, epics and subtasks, blocked cards, cards whose workflow is paused, escalated, waiting or running;
- limit: an agent card in In progress blocks at limit 1; a person's card does not; limit 2 lets it through;
- a manual drag to Done → no request;
- sprint not active → nothing, no event;
- `cannot_use_agent` → note, and the next card starts;
- no starter → `no_starter`;
- Keep the branch → `not_merged`, no request;
- an error raised inside `request` leaves the workflow finished; an error inside `tick` closes the request as `failed` and is not retried;
- `finish_workflow` twice for one task cannot make two requests.

Backend, in `backend/tests/git/test_tracking.py` style (fake GitHub): pull request with no review → `waiting_merge` at the finish, `pending` after `pr_refresh` sees the merge, started after `tick`; review Human → started after the merge is seen.

Backend, `backend/tests/projects/test_projects.py`: the option round-trips, members get 403, the limit refuses 0 and 11, `auto_start_by` is set on off→on only and cleared on off.

Migration: up, down, up.

Frontend (Vitest): `WorkflowSettings.test.tsx` (the checkbox and limit load and save, the notes follow the selects, disabled with sprints off, the read-only line); `ActivityThread.test.tsx` (each new line).

Playwright (optional): with the option on and a fake agent, finishing one task starts the next.

Checks: `npx tsc --noEmit`, eslint, Vitest, backend `tests/workflow`, `tests/mcp`, `tests/git`, `tests/projects`.

## Risks
- **A merge is never seen** (repository not connected, connection removed): the chain stops. Shown by the "Waiting for the pull request to merge" line with no "Started … next" after it.
- **The loop stops** (an exception every tick): requests stay `pending`. Shown by "auto-start failed" in the API log and pending rows older than a minute.
- **Back-to-back unattended runs** make MC-214 (runner disconnects with parallel runs) and MC-256 (read-only check with parallel tasks) more likely, most of all with a limit above 1.
- **The starter's notifications** about the started task are marked read, because `record_event` treats the event's actor as having acted. Small; the plan may record the start without that side effect if it is cheap.
- **Locks**: the tick holds the request, the project advisory lock and one candidate at a time, never the finished task, so it cannot block or deadlock a finish.

## Deferred
- Filling several free slots after one finish. Reopen when projects use a limit above 1 and expect it to ramp up.
- Counting workflows started with the Start button whose card stayed in To do. Reopen if the limit is seen exceeded.
- Auto-start after a connect-only agent's finish. Reopen when someone chains connect-only work.
- An organization default for the option. Reopen when several projects want it on from creation.
- A reminder when a request has waited long for its merge. Reopen if chains are found stalled unnoticed.

## Out of scope
- Starting tasks outside the active sprint, or from Backlog.
- Chaining a task onto the previous task's unmerged branch.
- Changes to triggers, run limits, queueing or notifications.
- Fixing MC-214 and MC-256.
