# MC-255 plan: the runner removes the worktrees of finished tasks

## Goal

A finished task's (or answered question's) worktree is removed from the developer's machine once the retention has passed, with its service sets, local branch and `branch-starts` record. A worktree holding uncommitted work or an unsafe commit is never removed, and `megoocolab-runner worktrees prune` clears the backlog under the same rules.

## Architecture

The server answers an **inventory check** (`POST /api/runner/worktrees/check`) from current data only (`backend/app/runner/worktrees.py: judge`). When something may have been released, it publishes a `worktrees.released` user event (`released`), and the runner socket turns that into a data-less `worktrees_check` message for runners with `worktrees/1`. The runner makes a **pass**: list the worktrees, ask the server, apply the retention, run the removal check under an OS file lock that runs also hold, then remove. The automatic loop (`jobs.sweepWorktrees`) and the CLI (`worktrees prune`) both call `prune.Pass`.

## File map

**Backend**
- `backend/app/runner/protocol.py`: add `WorktreesCheck`, add it to `ServerMessage`.
- `backend/app/runner/registry.py`: `WORKTREES_CAPABILITY = "worktrees/1"`.
- `backend/app/runner/router.py`: `_serve` sends `WorktreesCheck` on `worktrees.released`.
- `backend/app/runner/worktrees.py` (new): `judge`, `released`, the Pydantic models.
- `backend/app/runner/worktrees_router.py` (new): the endpoint. Registered in `backend/app/main.py` beside `runner_images_router`.
- Hooks: `backend/app/workflow/engine.py` (`move_to_category`), `backend/app/tasks/service.py` (`move_task`), `backend/app/git/service.py` (`apply_status`), `backend/app/tasks/removal.py` (`remove_task`), `backend/app/projects/router.py` (`delete_project`), `backend/app/a2a/service.py` (`on_answered`, `withdraw`).
- `frontend/src/lib/api-types.ts`: regenerated (`npm run gen:api`). No frontend code changes. `frontend/src/lib/realtime.ts` `invalidationsFor` falls to `default: return []` for the `worktrees` kind, which confirms the risk in the design.
- Tests: `backend/tests/runner/test_worktrees_ws.py`, `backend/tests/runner/test_worktrees_judge.py`, `backend/tests/runner/test_worktrees_released.py` (new). Hook cases also go into `backend/tests/git/test_tracking.py`, `backend/tests/tasks/test_move.py` and `backend/tests/a2a/test_answer.py`.

**Runner** (`runner/`)
- `internal/protocol/protocol.go`: `TypeWorktreesCheck`, `CapabilityWorktrees`, add it to the hello.
- `internal/config/config.go`: `WorktreeRetentionDays`, `Retention()`. `cmd/login.go`: keep it.
- `internal/worktree/list.go` (new): `Root`, `PathFor`, `List`, `LastRun`.
- `internal/worktree/use.go`, `use_unix.go`, `use_windows.go` (new): the use lock.
- `internal/worktree/check.go` (new): `RepoOf`, `Check`, the keep reasons.
- `internal/worktree/prove.go` (new): `Prover` (safe commits).
- `internal/worktree/remove.go` (new): `Discard` (exported `discard`) and `Remove` (worktree plus branches).
- `internal/gitstate/stash.go` (new): `StashedOn`.
- `internal/startbranch/store.go`: `Forget`.
- `internal/testserver/testserver.go`: fake `/api/runner/worktrees/check`.
- `internal/prune/` (new): `client.go` (`Ask`), `prune.go` (`Pass`).
- `internal/jobs/manager.go`: runs take the use lock. `internal/jobs/worktrees.go` (new): `sweepWorktrees`, kick, logging. `Dispatch` handles `worktrees_check`.
- `cmd/run.go`: wire the retention into the manager. `cmd/worktrees.go` (new) and `cmd/root.go`: `worktrees prune`.
- `runner/README.md`: docs.

## Appendix A: runner Go interfaces (names used by every step)

```go
// ---- package protocol
const TypeWorktreesCheck = "worktrees_check"
// CapabilityWorktrees: the runner answers worktrees_check with a pass, asking POST /api/runner/worktrees/check.
const CapabilityWorktrees = "worktrees/1"
type WorktreesCheck struct{ Type string `json:"type"` }

// ---- package config
type Config struct {
    URL   string `json:"url"`
    Token string `json:"token"`
    // WorktreeRetentionDays: days between a release and the removal; nil is 7, 0 removes at the next pass,
    // negative turns the automatic removal off.
    WorktreeRetentionDays *int `json:"worktree_retention_days,omitempty"`
}
const DefaultRetentionDays = 7
func (c Config) Retention() (d time.Duration, auto bool)

// ---- package worktree: list.go
type Entry struct {
    AgentID, Key string
    Path string // <cacheRoot>/worktrees/<agent>/<key>; the folder may be gone when only its lock file is left
}
func Root(cacheRoot string) string                         // filepath.Join(cacheRoot, "worktrees")
func PathFor(cacheRoot, agentID, key string) (string, error) // safeID checks plus the escape check EnsureFrom does
func List(cacheRoot string) ([]Entry, error)                 // sorted by AgentID, Key
func LastRun(path string) time.Time

// use.go
var ErrInUse = errors.New("in use by a run")
type Use struct { /* f *os.File; path string; created bool */ }
func LockPath(path string) string // path + ".lock"
func TryUse(path string, created time.Time) (*Use, error) // never waits; ErrInUse when held; a new lock file gets mtime `created`
func AwaitUse(ctx context.Context, path string) (*Use, error) // TryUse(path, time.Now()) every 100 ms until ctx ends
func (u *Use) Created() bool
func (u *Use) Removing() (repo string, ok bool) // the lock file says "removing\n<repo>\n"
func (u *Use) MarkRemoving(repo string) error
func (u *Use) ClearMark() error // truncate to 0
func (u *Use) Release(touch bool) // touch: mtime = now (a run's end); then unlock and close
func (u *Use) Delete() error      // unlock, close, remove the lock file
func RemovingMark(path string) (repo string, ok bool) // reads the lock file without taking the lock
// use_unix.go (//go:build !windows):  tryLock(f) = unix.Flock(fd, LOCK_EX|LOCK_NB), EWOULDBLOCK -> false; unlock = LOCK_UN
// use_windows.go: windows.LockFileEx(h, LOCKFILE_EXCLUSIVE_LOCK|LOCKFILE_FAIL_IMMEDIATELY, 0, 1, 0, ol) with
//   ol.OffsetHigh = 1 (byte 2^32, so the content stays readable by other handles); ERROR_LOCK_VIOLATION -> false;
//   UnlockFileEx for unlock.

// check.go
const (
    KeepNoRepo            = "repository not found"
    KeepLocked            = "locked with git worktree lock"
    KeepUncommitted       = "uncommitted changes"
    KeepStash             = "a stash on its branch"
    KeepOriginUnreachable = "origin unreachable"
)
func RepoOf(path string) (string, error)
// Check is the removal check after the use lock: repository known, nothing uncommitted, every commit safe.
// why is "" when the worktree may go.
func Check(ctx context.Context, path, key string, p *Prover, mergedHeads []string) (repo, why string)

// prove.go
type Prover struct { /* FetchTimeout; mu; origins map[repo]*origin */ }
func NewProver() *Prover // FetchTimeout 2 min
// Safe is "" when commit stays reachable once every local branch named ownPrefix+"*" is gone, else the reason.
func (p *Prover) Safe(ctx context.Context, repo, commit, ownPrefix string, mergedHeads []string) string

// remove.go
func Discard(repo, path string, logw io.Writer) // the existing discard, exported
// Remove discards the worktree, then deletes each safe local branch "megoo/<key>-*" no other worktree needs.
func Remove(ctx context.Context, repo, path, key, cacheRoot string, p *Prover, logw io.Writer) (deleted []string, err error)

// ---- package gitstate: stash.go
// StashedOn reports a stash entry made on a branch named prefix+"*" (or on the branch HEAD is on). dir must be pinned.
func StashedOn(dir, prefix string) (bool, error) // ownStash(dir, ownBranch(prefix, headRef)) != ""

// ---- package startbranch
func Forget(dir, repo, branch string) error // remove storePath(dir, repoKey(repo), branch); a missing file is not an error

// ---- package prune
type Item struct { AgentID string `json:"agent_id"`; Key string `json:"key"` }
type Answer struct {
    AgentID     string     `json:"agent_id"`
    Key         string     `json:"key"`
    State       string     `json:"state"`  // needed | released | unknown
    Reason      string     `json:"reason,omitempty"`
    ReleasedAt  *time.Time `json:"released_at,omitempty"`
    MergedHeads []string   `json:"merged_heads,omitempty"`
}
const BatchLimit = 2000
var ErrServer = errors.New("could not ask the server")
func Ask(ctx context.Context, client *http.Client, base, token string, items []Item) ([]Answer, error)

type Options struct {
    CacheRoot        string
    ServerURL, Token string
    HTTPClient       *http.Client     // nil: 60 s timeout
    Retention        time.Duration
    DryRun           bool
    Now              func() time.Time // nil: time.Now
    Log              io.Writer        // git and Docker details; nil: io.Discard
    OnResult         func(Result)     // called once per entry, as soon as it is decided
}
type Result struct { Entry worktree.Entry; Removed bool; Why string }
func Pass(ctx context.Context, o Options) ([]Result, error) // error wraps ErrServer when the server could not be asked
```

## Appendix B: backend interfaces

```python
# backend/app/runner/worktrees.py
WORKTREES_RELEASED = "worktrees.released"
MAX_ITEMS = 2000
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

async def judge(db: AsyncSession, user: User, items: list[WorktreeItem]) -> list[WorktreeAnswer]: ...
async def released(db: AsyncSession, *, task_ids=(), question_ids=()) -> None:
    """One Event(type=WORKTREES_RELEASED, user_id=owner) per owner of an agent with a run on these tasks or
    questions (lists or selects of ids). Inside the caller's transaction; call it before a delete."""

# backend/app/runner/worktrees_router.py
class CheckIn(BaseModel):
    worktrees: list[WorktreeItem] = Field(max_length=MAX_ITEMS)
class CheckOut(BaseModel):
    worktrees: list[WorktreeAnswer]
@router.post("/api/runner/worktrees/check", response_model_exclude_none=True)
async def check_worktrees(body: CheckIn, request: Request, db: DbSession) -> CheckOut
```

`judge`, item by item. Load the user's agents (`Agent.id.in_(uuids), Agent.owner_id == user.id`) and the projects by key in one query each.
1. `agent_id` isn't a UUID, or the agent is missing or isn't the user's: `unknown`.
2. The key doesn't match `KEY_RE`: `unknown`.
3. No project with that key: `released`, `deleted`.
4. **Task** (no `Q`): `Task` by `(project_id, number)`.
   - It exists and the agent has no `AgentRun` on it: `unknown` (privacy).
   - Its column's category isn't `done`: `needed`.
   - A `TaskPullRequest` with `connection_id` set and `state == "open"`: `needed`.
   - Any `AgentRun` on the task with status in `ACTIVE_STATUSES`: `needed`.
   - Otherwise `released`. `reason` is `pr_merged` when any pull request's `state == "merged"`, else `pr_closed` when a followed one's `state == "closed"`, else `done`. `released_at` is the max of `completed_at` (or `updated_at` when it is null), the `merged_at` of merged rows and the `updated_at` of closed rows. `merged_heads` is the `head_sha` of merged rows with `connection_id` set (non-null), or `None` when empty.
   - It doesn't exist and `number < project.next_task_number`: `released`, `deleted` when the agent has an `AgentBinding` on the project or any `AgentRun` on a task of the project (or a question to it); else `unknown`.
   - Otherwise `unknown`.
5. **Question** (`Q`): `Question` by `(target_project_id, number)`.
   - It exists and the agent has no `AgentRun` with that `question_id`: `unknown`.
   - `answered`: `released`, `answered`, `released_at = answered_at`.
   - `withdrawn`: `released`, `withdrawn`, `released_at = updated_at`.
   - Otherwise `needed`.
   - It doesn't exist: the same as for a task, with `next_question_number`.

## Steps

### Step 1. protocol (runner): `worktrees_check` and the capability `worktrees/1`

**Test first.** In `runner/internal/protocol/protocol_test.go`, add `TestHelloAdvertisesWorktrees` (copy `TestHelloAdvertisesSteer`; it checks for `CapabilityWorktrees`). Add `TestWorktreesCheckDecodes`: `Decode([]byte(`{"type":"worktrees_check"}`))` gives `Type == TypeWorktreesCheck`.

Run `cd runner && go test ./internal/protocol/`. Expected: a build failure (undefined `CapabilityWorktrees`).

**Implement** in `runner/internal/protocol/protocol.go`, as in Appendix A: `TypeWorktreesCheck` in the type list, `CapabilityWorktrees` with its comment, `WorktreesCheck`, and `CapabilityWorktrees` appended to the list in `NewHello`.

Run `go test ./internal/protocol/ && go vet ./...`: pass.

Commit: `feat(runner): the protocol has worktrees_check and the capability worktrees/1 (MC-255)`.

### Step 2. Backend: the socket sends `worktrees_check` on `worktrees.released`

**Test first.** New `backend/tests/runner/test_worktrees_ws.py`. Reuse `_owner`, `_mint`, `_agent`, `_hello`, `_next_welcome`, `URL` from `tests/runner/test_runner_ws.py`. Publish with `async with SessionLocal() as s: await publish(s, Event(type="worktrees.released", user_id=...)); await s.commit()`, run through `tc.portal.call` where the test is sync with the socket open.
- `test_runner_with_capability_gets_worktrees_check`: hello with `CURRENT_CAPABILITIES + ("worktrees/1",)`, then publish for the owner. The next non-welcome frame is `{"type": "worktrees_check"}`.
- `test_runner_without_capability_gets_nothing`: hello without it, publish, then publish `agents.updated` for the user. The next frame is a welcome or `config_changed`, never `worktrees_check`.
- `test_other_users_runner_gets_nothing`: two users with their own runners. Publish for user A, then `agents.updated` for B: B never sees `worktrees_check`.

Run from `backend/`: `megoocolab-runner services run test -- uv run pytest tests/runner/test_worktrees_ws.py -q`. Expected: the first test times out or fails (no frame).

**Implement.**
- `registry.py`: `WORKTREES_CAPABILITY = "worktrees/1"`, with a comment in the style of the others.
- `protocol.py`: `class WorktreesCheck(BaseModel): type: Literal["worktrees_check"] = "worktrees_check"` with a docstring, added to `ServerMessage`.
- `router.py` `_serve`: in the `if ev.user_id == conn.user_id and ev.project_id is None:` block, add a branch `elif ev.type == WORKTREES_RELEASED and WORKTREES_CAPABILITY in conn.capabilities:` that sends `WorktreesCheck()` in `try/except RunnerClosed: return`. Import `WORKTREES_RELEASED` from `app.runner.worktrees`, created here holding only the constant; step 3 fills it.

Run the test file again, plus `tests/runner/test_runner_ws.py`: pass.

Commit: `feat(runner): the server tells a runner with worktrees/1 to check its worktrees on a release (MC-255)`.

### Step 3. Backend: `judge` and `POST /api/runner/worktrees/check`

**Test first.** New `backend/tests/runner/test_worktrees_judge.py`. Build rows directly in `db`: the project via `make_project(client, db, "PAY")`, tasks as in `tests/search/test_documents.py::_task` (column by category), `Agent(owner_id=..., name=..., program="claude_code")`, `AgentRun(task_id=..., agent_id=..., requested_by=..., policy="workspace", status="completed", prompt="p")`, `TaskPullRequest(task_id=..., url=..., connection_id=..., state=..., merged_at=..., head_sha=...)`, and `Question` rows as in `tests/a2a/test_answer.py`. Set `project.next_task_number` and `next_question_number` by hand. Call `judge(db, owner, [WorktreeItem(...)])`. One test per row of the Appendix B rules:
- an unknown or foreign agent, a non-UUID `agent_id`, a bad key;
- a missing project;
- not Done; Done with a followed open pull request; Done with a queued run;
- Done and merged (`pr_merged`, `merged_heads`, `released_at` = merge time);
- Done with a followed pull request closed;
- Done with an unfollowed open pull request (`done`);
- a production fix with two pull requests (`main` merged, `back_merge` open and followed: `needed`; then both merged: two `merged_heads`);
- a deleted task with a binding (`deleted`, no `released_at`), without a binding or run (`unknown`), at or above the counter (`unknown`);
- an existing task the agent never ran on (`unknown`);
- a question answered, withdrawn, open, or deleted;
- the order of a mixed list.

Endpoint tests in the same file, through `tc_factory` and `_mint` from `test_runner_ws.py`:
- 401 with no token, and with an `mcp`-only token;
- 422 with 2,001 entries;
- 200 with the answer in request order, and `reason`, `released_at` and `merged_heads` left out for `needed`.

Run `megoocolab-runner services run test -- uv run pytest tests/runner/test_worktrees_judge.py -q`. Expected: ImportError.

**Implement** `backend/app/runner/worktrees.py` (`judge` and the models, Appendix B) and `backend/app/runner/worktrees_router.py`. Authenticate like `app/images/runner_router.py`: `bearer_token(request)`, then `resolve_bearer(db, raw, scope=TokenScope.runner)`, else 401 `"unauthorized"`; the user is `resolved[0]`. Register `runner_worktrees_router` in `backend/app/main.py` after `runner_images_router`. Then, from `frontend/`, run `npm run gen:api` and commit `frontend/src/lib/api-types.ts` and `openapi.json` if they change.

Run the test file: pass. Then `npx tsc --noEmit` from `frontend/`: pass.

Commit: `feat(runner): the server answers a runner's inventory of worktrees: needed, released or unknown (MC-255)`.

### Step 4. Backend: publish `worktrees.released` where a worktree may be released

**Test first.** Spy with `monkeypatch.setattr(app.runner.worktrees, "publish", spy)` (spy records events, then calls the real `publish`).
- New `backend/tests/runner/test_worktrees_released.py`:
  - `released` publishes one event per owner (two agents of one owner give one event; two owners give two), and nothing for tasks with no runs;
  - a task delete through `DELETE /api/projects/PAY/tasks/{n}` publishes for the owner of an agent that ran on it, including a subtask's runner;
  - a project delete (admin) publishes for task and question runners;
  - the transaction rule, as in `tests/realtime/test_ws.py::test_publish_inside_rolled_back_transaction_is_not_delivered`: `released` in a rolled-back session delivers nothing, in a committed one it delivers `worktrees.released`;
  - a workflow finish with no pull request: `engine.move_to_category(db, task, ColumnCategory.done)` on a task with a run publishes, and a second call (already Done) doesn't.
- `backend/tests/tasks/test_move.py`: `test_move_into_done_publishes_worktrees_released` (the task has an `AgentRun`); moving between non-Done columns publishes nothing.
- `backend/tests/git/test_tracking.py`: in the flows of `test_merged_pr_finishes_waiting_workflow` and `test_closed_pr_escalates_and_accept_or_retry`, assert the spy saw `worktrees.released` once the provider reports merged or closed. Add `test_unchanged_status_publishes_nothing`.
- `backend/tests/a2a/test_answer.py`: a human answer and a withdrawal (`withdraw`) each publish for the answering run's owner.

Run `megoocolab-runner services run test -- uv run pytest tests/runner/test_worktrees_released.py tests/tasks/test_move.py tests/git/test_tracking.py tests/a2a/test_answer.py -q -n auto`. Expected: the new assertions fail.

**Implement** `released` (Appendix B): `select(distinct(Agent.owner_id)).join(AgentRun, AgentRun.agent_id == Agent.id).where(or_(AgentRun.task_id.in_(task_ids), AgentRun.question_id.in_(question_ids)))`, leaving out an empty side, then `publish(db, Event(type=WORKTREES_RELEASED, user_id=owner))` for each. Call it:
- `engine.move_to_category`: inside `if column.category == ColumnCategory.done and not was_done:`, `task_ids=[task.id]`;
- `tasks/service.move_task`: the same condition, `task_ids=[task.id]` (before the `current_run` lines);
- `git/service.apply_status`: keep `old = row.state` before overwriting. After `if not changed: return`, when `status.state in ("merged", "closed") and old != status.state`, `task_ids=[task_id]`;
- `tasks/removal.remove_task`: first, before `stop_runs_before_delete`, `task_ids=service.deleted_with(task)`;
- `projects/router.delete_project`: before `stop_runs_before_delete`, `task_ids=task_ids, question_ids=question_ids`;
- `a2a/service.on_answered` and `withdraw` (after `q.status = withdrawn`): `question_ids=[q.id]`.

Import the module locally inside the function wherever a module-level import would cycle, as the surrounding code does (`from app.runner import worktrees  # local: ...`).

Run the command again: pass.

Commit: `feat(runner): a finished, merged, closed, answered or deleted task tells its runners to check their worktrees (MC-255)`.

### Step 5. config: `worktree_retention_days`, kept by `login`

**Test first.** `runner/internal/config/config_test.go`, with `isolate(t)`:
- `TestRetentionDefaultsToSevenDays`: `Config{}.Retention()` is `(168h, true)`;
- `TestRetentionZeroAndNegative`: 0 gives `(0, true)`; -1 gives `(0, false)`;
- `TestRetentionRoundTrips`: `Save` with 3, then `Load` gives 3, and a file without the key loads as nil.

`runner/cmd/login_test.go`: `TestLoginKeepsRetention`. Write `runner.json` with `worktree_retention_days: 2`, then run `newLoginCmd()` against an `httptest` server answering `/api/auth/me` 200 and `/api/tokens/self` `{"scopes":["runner"]}`. The file still has 2 and the new token.

Run `cd runner && go test ./internal/config/ ./cmd/ -run 'Retention'`. Expected: build failure.

**Implement** as in Appendix A. In `login.go`, before `config.Save`: `prev, _ := config.Load()`, then save `config.Config{URL: base, Token: token, WorktreeRetentionDays: prev.WorktreeRetentionDays}`.

Run again, and `go vet ./...`: pass.

Commit: `feat(runner): worktree_retention_days in runner.json, kept by login (MC-255)`.

### Step 6. worktree: list the worktrees, the use lock, and the last run

**Test first.** New `runner/internal/worktree/use_test.go` and `list_test.go`:
- `TestListFindsWorktreesAndLockOnlyEntries`: dirs `a1/MC-1`, `a1/MC-Q2`, a file `a1/MC-3.lock` (no folder), a symlink `a1/MC-4`, an unsafe `a1/.x`, and a stray file `a1/notes.txt`. `List` gives MC-1, MC-3 and MC-Q2, sorted.
- `TestPathForRejectsUnsafeIDs`.
- `TestTryUseIsExclusive`: the second `TryUse` gives `ErrInUse`; after `Release(false)` it succeeds.
- `TestUseHoldsAcrossProcesses`: start the test binary with `WORKTREE_HOLD_USE=<path>` and `WORKTREE_HOLD_READY=<file>`. In `TestMain` that branch takes `TryUse`, writes the ready file and sleeps a minute. The parent gets `ErrInUse`; after killing the child, `TryUse` succeeds (a crash leaves no stale lock).
- `TestAwaitUseWaitsAndHonoursCtx`.
- `TestReleaseTouchSetsLastRun`: `Release(true)` makes `LastRun` about now.
- `TestTryUseSetsCreatedTime`: a new lock file's mtime is `created`, and `Release(false)` leaves it.
- `TestRemovingMarkRoundTrip`: `MarkRemoving("/r")`, then `RemovingMark(path)` gives `/r` without the lock, `ClearMark` clears it, and `Delete` removes the file.
- `TestLastRunFallsBackToGitAdminFiles`: a real worktree (`newRepo` and `Ensure`) with no lock file. `LastRun` is the newest of the folder and of the admin `HEAD`, `index` and `logs/HEAD` (set the times with `os.Chtimes`).

Run `cd runner && go test ./internal/worktree/ -run 'List|PathFor|Use|Removing|LastRun'`. Expected: build failure.

**Implement** `list.go`, `use.go`, `use_unix.go`, `use_windows.go` (Appendix A). Notes:
- `List` reads `Root/<agent>/` entries with `os.Lstat` semantics: a directory with a `safeID` name, or `<safeID>.lock` with no directory beside it. `os.ReadDir` doesn't follow links, so skip `ModeSymlink`.
- The lock file opens `O_RDWR|O_CREATE`, mode 0o600, after `MkdirAll(dir, 0o755)`. Note when it is created and `Chtimes(created, created)`.
- `LastRun`: the lock file's mtime when it exists, else the newest of the folder and the admin files (admin dir from the `.git` file's `gitdir:` line, as `broken` reads it).
- Use `golang.org/x/sys/unix` and `golang.org/x/sys/windows` (already in `go.mod`). Check `GOOS=windows go vet ./internal/worktree/` builds.

Run again, plus `GOOS=windows go vet ./internal/worktree/` and `go vet ./...`: pass.

Commit: `feat(runner): an OS file lock beside each worktree marks it in use, and its time is the last run (MC-255)`.

### Step 7. jobs: a run holds its worktree's use lock

**Test first.** `runner/internal/jobs/manager_test.go`, reusing the fake-agent harness the existing run tests use (`TestRunStartsFromBranchAndReports` shows the set-up):
- `TestRunHoldsWorktreeUseLock`: while the fake agent is in its turn, `worktree.TryUse(path, time.Now())` gives `ErrInUse`. After `run_finished` it succeeds, and `LastRun(path)` is at or after the run's start.
- `TestRunFinishesAnInterruptedRemoval`: before the run, take `TryUse` on the task's path, `MarkRemoving(repo)`, and leave a half-removed folder (an unregistered directory with a file). Release it. The run completes in a fresh worktree, and the lock file no longer says removing.
- `TestDraftAndCronRunsTakeNoUseLock`: no `.lock` appears under `worktrees/`.

Run `cd runner && go test ./internal/jobs/ -run 'UseLock|InterruptedRemoval|TakeNoUseLock'`. Expected: fail.

**Implement** in `drive` (`runner/internal/jobs/manager.go`), in the task-run `else` branch, before `worktree.EnsureFrom`:

```go
wtPath, err := worktree.PathFor(m.cacheRoot, rs.AgentID, rs.Task.Key)
if err != nil {
	return fail("worktree_failed", err)
}
// held until drive returns, after the services and the git capture: a pass never removes a worktree a run is using
use, err := worktree.AwaitUse(r.ctx, wtPath)
if err != nil {
	return fail("worktree_failed", err)
}
defer use.Release(true)
if marked, ok := use.Removing(); ok { // a removal stopped part-way: finish it, the run gets a fresh worktree
	worktree.Discard(marked, wtPath, logf)
	_ = use.ClearMark()
}
```

Add `Discard` to `worktree.go` (`func Discard(repo, path string, logw io.Writer) { discard(repo, path, logw) }`) in this step.

Run again, plus `go test ./internal/jobs/ ./internal/worktree/` and `go vet ./...`: pass.

Commit: `feat(runner): a task or answering run holds its worktree's use lock from before the worktree is made until it ends (MC-255)`.

### Step 8. gitstate.StashedOn and startbranch.Forget

**Test first.**
- `runner/internal/gitstate/stash_test.go`, with the package's own repository helpers (`allowImplicitPin` is on in its tests):
  - `TestStashedOnFindsTheTasksStash`: a stash made on `megoo/MC-1-x` gives true for prefix `megoo/MC-1-`;
  - a stash on `main` gives false;
  - no stash gives false.
- `runner/internal/startbranch/startbranch_test.go`: `TestForgetRemovesTheRecord` (`Remember`, `Forget`, then `Recall` false). `Forget` of a missing record is nil.

Run `cd runner && go test ./internal/gitstate/ ./internal/startbranch/ -run 'StashedOn|Forget'`. Expected: build failure.

**Implement** `gitstate/stash.go`: `head, err := branchRef(dir)`, then `ids, err := ownStash(dir, ownBranch(prefix, head))`, then `return ids != "", err`. Add `startbranch.Forget` to `store.go` (Appendix A).

Run again and `go vet ./...`: pass.

Commit: `feat(runner): gitstate tells whether a task's branch has a stash, and a branch-starts record can be forgotten (MC-255)`.

### Step 9. worktree: the removal check before safety (repository, lock, uncommitted)

**Test first.** New `runner/internal/worktree/check_test.go`. Use `newRepo` and `runGit` from `worktree_test.go`, and make a worktree with `Ensure(ctx, nil, repo, cache, "a1", "MC-1", "t")`. In this step `Check` is called with a `Prover` stub (a nil `*Prover` is "skip the commit check" in this step only; step 10 makes it required):
- `TestRepoOfFindsTheClone`: `RepoOf(path)` is `repo`. Also: a missing `.git` file, a `gitdir` naming nothing, and a common dir not named `.git` each give an error;
- `TestCheckKeepsBrokenOrUnregistered`: delete the `.git` file → `KeepNoRepo`; `git worktree remove` from git's side but leave the folder → `KeepNoRepo`;
- `TestCheckKeepsGitLocked`: `git worktree lock --reason mine` → `KeepLocked`; an `initializing` lock → `KeepNoRepo`;
- `TestCheckKeepsUncommittedAndUntracked`: a modified tracked file, then an untracked file, each → `KeepUncommitted`;
- `TestCheckIgnoresIgnoredFilesAndMegoocolab`: an ignored `node_modules/x` and a `.megoocolab/x` → `""`;
- `TestCheckKeepsAStashOnItsBranch`: make a change, `git stash`, so the tree is clean → `KeepStash`.

Run `cd runner && go test ./internal/worktree/ -run 'RepoOf|Check'`. Expected: build failure.

**Implement** `check.go`:
- `RepoOf` reads `<path>/.git` (`gitdir: <admin>`), then `<admin>/commondir` (relative to admin) → the common dir. It requires `filepath.Base(common) == ".git"`, and the repository is `filepath.Dir(common)`.
- `Check`, in order:
  1. `RepoOf` fails → `KeepNoRepo`;
  2. `worktreeEntry(repo, path)`: not registered → `KeepNoRepo`; lock `initializingLock` → `KeepNoRepo`; any other lock → `KeepLocked`;
  3. `gitstate.Pin(path, repo)` fails → `KeepNoRepo`;
  4. `gitstate.Read(path)`: an error → `KeepNoRepo`; `Dirty` → `KeepUncommitted`;
  5. `gitstate.StashedOn(path, "megoo/"+key+"-")` true or an error → `KeepStash`;
  6. `st.Head == nil` → `""`;
  7. `p.Safe(ctx, repo, *st.Head, "megoo/"+key+"-", mergedHeads)`, skipped while `p == nil`.

Run again and `go vet ./...`: pass.

Commit: `feat(runner): the removal check keeps a worktree with no known repository, a git lock, uncommitted work or a stash (MC-255)`.

### Step 10. worktree: `Prover`, when a commit is safe

**Test first.** New `runner/internal/worktree/prove_test.go`. Set-up: a bare `origin.git`, a clone `repo` with `main` pushed, and a worktree `MC-1` on `megoo/MC-1-t`.
- `TestSafeWhenPushed`: commit, `git push origin megoo/MC-1-t` → `""`.
- `TestUnsafeWhenOnlyLocal`: commit, no push → `"1 commits are not on origin"`. Use the format `"%d commits are not on origin"`, from `rev-list --count <commit> --not --remotes=origin` after the fetch.
- `TestDeletedRemoteBranchDoesNotCount`: push, fetch, then delete the branch on origin (`git -C origin.git branch -D`); the local `origin/megoo/MC-1-t` still exists → unsafe.
- `TestSafeInAnotherLocalBranch`: `git branch keep <commit>` → `""`. A branch `megoo/MC-1-other` doesn't count.
- `TestSafeWhenMergedHead`: commit, push the branch, delete it on origin. `mergedHeads = [commit]` → `""`. An ancestor of a merged head that is fetchable (push `merged-ref` holding a child commit to origin, then delete the local copy) → `""`. A different commit → unsafe.
- `TestOriginUnreachable`: set `origin` to a missing path → `KeepOriginUnreachable`. A second `Safe` in the same `Prover` doesn't fetch again (count calls with a `GIT_TRACE` file, or check `p.origins` has one entry). A new `Prover` after fixing the URL → `""`.
- `TestNoOriginRemote` → `KeepOriginUnreachable`.

Run `cd runner && go test ./internal/worktree/ -run 'Safe|Unsafe|Merged|Origin'`. Expected: build failure.

**Implement** `prove.go`. `Safe(ctx, repo, commit, ownPrefix, mergedHeads)`:
1. `git for-each-ref --contains <commit> --format=%(refname:short) refs/heads/`: any name without `ownPrefix` → `""`.
2. Each merged head `h` (40 or 64 hex only): `h == commit` → `""`. Otherwise, when `cat-file -e h^{commit}` fails, `fetch --no-tags origin h` (bounded, errors ignored). Then `merge-base --is-ancestor commit h` succeeds → `""`.
3. `origin(repo)`, once per repository per `Prover` (key: `repo` cleaned): `ls-remote --heads origin` (`gitstate.RunContext` with `FetchTimeout`) → map name→sha, then `fetch --no-tags origin`. Either failing records `KeepOriginUnreachable` for the pass.
4. `for-each-ref --contains <commit> --format='%(refname) %(objectname)' refs/remotes/origin/`: a ref `refs/remotes/origin/<n>` whose sha equals `heads[n]` → `""`.
5. Otherwise `fmt.Sprintf("%d commits are not on origin", n)`.

Every git call goes through `gitstate.Run` or `RunContext`. In `Check`, drop the nil-`Prover` skip and update the step 9 tests to pass `NewProver()` with a pushed branch.

Run `go test ./internal/worktree/` and `go vet ./...`: pass.

Commit: `feat(runner): a commit counts as safe on a branch origin has now, in another local branch, or in a merged pull request's head (MC-255)`.

### Step 11. worktree: `Remove`, the worktree and its branches

**Test first.** New `runner/internal/worktree/remove_test.go` (origin set-up from step 10):
- `TestRemoveDeletesWorktreeAndSafeBranch`: a pushed `MC-1` → the folder is gone, `git worktree list` lacks it, `megoo/MC-1-t` is deleted, and `deleted == ["megoo/MC-1-t"]`.
- `TestRemoveKeepsUnsafeBranch`: the worktree is detached at a pushed commit while `megoo/MC-1-t` has an extra unpushed commit → the worktree goes, the branch stays, and the log says why.
- `TestBranchGoesWithTheLastWorktree`: agent `a1` has `MC-1` on the branch; agent `a2` has `MC-1` detached (the second `Ensure`). Removing `a1`'s keeps the branch; removing `a2`'s then deletes it.
- `TestRemoveFinishesAHalfRemovedWorktree`: the folder is already gone but still registered → no error, the registration is pruned and the branch deleted.

Run `cd runner && go test ./internal/worktree/ -run 'Remove|LastWorktree'`. Expected: build failure.

**Implement** `remove.go` `Remove(ctx, repo, path, key, cacheRoot, p, logw)`:
1. `discard(repo, path, logw)`. If `os.Lstat(path)` still finds the folder, return an error `could not remove: …`.
2. Branches: `for-each-ref --format=%(refname:short) refs/heads/megoo/<key>-`, keeping only names that start with `megoo/<key>-`.
3. Skip a branch that some worktree in `git worktree list --porcelain` has checked out. Skip every branch while another listed worktree lies under `Root(cacheRoot)` with base name `key`.
4. For the rest: `rev-parse <branch>`, then `p.Safe(ctx, repo, tip, "megoo/"+key+"-", nil)`. When it is `""`, `branch -D <branch>` and add it to `deleted`. Otherwise write `worktree: kept branch <b>: <why>` to `logw`.

Run `go test ./internal/worktree/` and `go vet ./...`: pass.

Commit: `feat(runner): removing a worktree deletes its local task branch when no other worktree needs it and its commits are safe (MC-255)`.

### Step 12. prune.Ask and the fake endpoint

**Test first.**
- `runner/internal/testserver/testserver.go`:
  - `SetWorktrees(fn func(items []map[string]string) []map[string]any)`. With `fn == nil` (the default) the path answers 404. It checks the bearer like the image route (401 otherwise) and replies `{"worktrees": fn(items)}`.
  - `WorktreeChecks() int` counts the requests.
- New `runner/internal/prune/client_test.go`:
  - `TestAskSendsAndDecodes`: the fake echoes `released` with `released_at` and `merged_heads`; decoded `ReleasedAt` and `MergedHeads` are right, and requests carry `Authorization: Bearer`.
  - `TestAskBatches`: 2,500 items make two requests (1–2000, 2001–2500), with answers joined in order.
  - `TestAskFailsOn404And401AndShortAnswer`: each wraps `ErrServer`.

Run `cd runner && go test ./internal/prune/`. Expected: build failure.

**Implement** `prune/client.go` (Appendix A): `POST base+"/api/runner/worktrees/check"`, a JSON body `{"worktrees": batch}`, and a body read through `io.LimitReader(…, 8<<20)`. Any status other than 200, a decode error, or an answer count that differs wraps `ErrServer` (`fmt.Errorf("%w: HTTP %d", ErrServer, code)`).

Run again and `go vet ./...`: pass.

Commit: `feat(runner): prune asks the server about its worktrees in batches of 2,000 (MC-255)`.

### Step 13. prune.Pass: one pass

**Test first.** New `runner/internal/prune/prune_test.go`. Use real git (origin, clone, `worktree.EnsureFrom` into `cache/worktrees/<agent>/<key>`), the fake server's `SetWorktrees`, and fake docker (copy `fakeDocker` from `internal/services/remove_test.go`; put a record with `services.Save(filepath.Join(cache,"services"), services.Record{Worktree: services.Canonical(path), …})`). `Now` is fixed.
- released, pushed, past retention → removed: folder, branch, `branch-starts` record (`startbranch.Remember` first), lock file, the empty agent folder, and the service set (a `down` call in the docker log, the record gone);
- uncommitted → kept with `uncommitted changes`, logged once;
- in use (`TryUse` held by the test) → kept with `in use by a run`;
- retention not reached → kept; the age counts from the later of `released_at` and the last run (lock-file mtime); `deleted` without `released_at` counts from the last run; retention 0 removes at once;
- answers `needed`, `unknown`, and a server 404 → nothing removed, and 404 returns an error wrapping `ErrServer`;
- reopened: the first pass's answer `released` with retention not reached; the second answer `needed` → kept;
- merged head with the remote branch gone → removed;
- origin unreachable → kept; fixed origin and a second pass → removed;
- an interrupted removal (lock-only entry marked `removing` with the repo, the branch still there) → finished without asking the server about it;
- `DryRun` → nothing changes on disk (no lock file created), results say what would be removed;
- unsafe agent folder names never reach the server.

Run `cd runner && go test ./internal/prune/`. Expected: build failure.

**Implement** `prune/prune.go` `Pass` (Appendix A):
1. `worktree.List`. Entries whose `RemovingMark` is set: `TryUse` (busy → kept, in use), then `finish` (below, without checks) unless `DryRun`. The rest go on.
2. None → return. `Ask` all (an error returns it).
3. For each answer: `needed` → kept `still needed`; `unknown` → kept `unknown to the server`. For `released`, `last := worktree.LastRun(path)`, `from := max(released_at, last)`; `now.Sub(from) < Retention` → kept `retention not reached (removable from YYYY-MM-DD)`.
4. `TryUse(path, last)` (`ErrInUse` → kept `in use by a run`). `worktree.Check(ctx, path, key, prover, answer.MergedHeads)`; a non-empty why → kept. `DryRun` → `Removed: true` (“would remove”); release, and when `Created()` remove the lock file.
5. `finish`: `MarkRemoving(repo)`, `services.CleanWorktree(ctx2min, cacheRoot/services, path)` (an error is logged and carries on), `worktree.Remove`, `startbranch.Forget(cacheRoot/branch-starts, repo, b)` for each deleted branch, `u.Delete()`, and `os.Remove` of the agent folder (fails harmlessly when it isn't empty). A `Remove` error → kept `could not remove: …` with the mark left.

Why text when removed: `pull request merged 2006-01-02`, `pull request closed …`, `done …`, `answered …`, `withdrawn …`, or `deleted`. `OnResult` is called for each.

Run again and `go vet ./...`: pass.

Commit: `feat(runner): a pass removes the released worktrees past their retention that pass the removal check (MC-255)`.

### Step 14. jobs: automatic passes

**Test first.** New `runner/internal/jobs/worktrees_test.go`:
- `TestWelcomeStartsAPass`: `Manager.WorktreesAuto = true` and `PassWorktrees` replaced by a counter. `Serve` against the testserver gives one pass after the first welcome; a second welcome on the same connection gives none; a reconnect gives one more.
- `TestWorktreesCheckStartsAPass`: `s.Send(protocol.WorktreesCheck{Type: "worktrees_check"})` → one more pass.
- `TestChecksDuringAPassCauseExactlyOneMore`: a pass blocks on a channel. Three checks arrive while it runs; after unblocking, exactly one more pass runs.
- `TestNoAutomaticPassWhenOff`: `WorktreesAuto = false` → none.
- `TestPassLogsRemovalsAndChangedReasonsOnce`: through the real pass against the fake server, a kept reason is logged once over two passes and again when it changes; a removal logs one line.

Run `cd runner && go test ./internal/jobs/ -run 'Pass|WorktreesCheck|AutomaticPass'`. Expected: build failure.

**Implement** `runner/internal/jobs/worktrees.go`:
- Manager fields: `WorktreesAuto bool`, `WorktreeRetention time.Duration`, `PassWorktrees func(context.Context)` (default `m.passWorktrees`, set in `New`), `wtKick chan struct{}` (cap 1, made in `New`), `wtWelcomed int` and `keptWhy map[string]string` (both guarded by `m.mu`).
- `kickWorktrees()`: a non-blocking send.
- `sweepWorktrees(ctx)`: a 24 h ticker; on a kick or a tick, run `PassWorktrees(ctx)`. It is a single goroutine, so passes never overlap.
- `passWorktrees` calls `prune.Pass` with `CacheRoot`, `ServerURL`, `Token`, `HTTPClient`, `Retention: m.WorktreeRetention` and `Log: m.Log`, and logs through `OnResult`: `worktrees: removed <agent>/<key> (<why>)`, and `worktrees: kept <agent>/<key>: <why>` only when the reason differs from `keptWhy`. A server error is logged once per distinct error text.
- In `Serve`: `if m.WorktreesAuto { go m.sweepWorktrees(ctx) }`.
- In `Dispatch`: on `TypeWelcome`, under `m.mu`, when `env.Conn != m.wtWelcomed`, set it and kick. Add a `case protocol.TypeWorktreesCheck: m.kickWorktrees()`.
- `cmd/run.go` `runConnection`: `mgr.WorktreeRetention, mgr.WorktreesAuto = cfg.Retention()`.

Run again, `go test ./internal/jobs/ ./cmd/` and `go vet ./...`: pass.

Commit: `feat(runner): the runner removes released worktrees after each connection, on worktrees_check and daily (MC-255)`.

### Step 15. cmd: `megoocolab-runner worktrees prune`

**Test first.** New `runner/cmd/worktrees_test.go`. The config is isolated as in `login_test.go` (`loadConfig` replaced); `cacheRoot` is redirected with `XDG_CACHE_HOME`/`LOCALAPPDATA`/`HOME` to a temp dir; the server is `testserver` with `SetWorktrees`.
- `TestParseOlderThan`: `7d`, `36h`, `0d`, `1h30m`; `x`, `-1d` and `7` are errors.
- `TestPruneDryRunRemovesNothingAndPrints`: output lines `would remove  MC-1  pull request merged 2026-11-20`, `kept  MC-2  uncommitted changes`, and a total line; the disk is unchanged.
- `TestPruneOlderThanReplacesRetention`: a `released_at` 2 days old is kept with the default and removed with `--older-than 1d`.
- `TestPruneDefaultsWhenAutoOff`: `worktree_retention_days: -1` → 7 days is used.
- `TestPruneExitCodes`: a 404 server → `exitError{1}` and a message on stderr; with kept worktrees → nil.
- Unknown agent lines show `<first 4 of agent>…/<key>`.

Run `cd runner && go test ./cmd/ -run 'Prune|OlderThan'`. Expected: build failure.

**Implement** `cmd/worktrees.go`:
- `newWorktreesCmd()` holds `prune`, with flags `--dry-run` and `--older-than`.
- `parseOlderThan`: a `d` suffix → days×24h, else `time.ParseDuration`; negative → error.
- Retention: the flag when set, else `cfg.Retention()`; when auto is off, `7*24h`.
- `prune.Pass` with `OnResult` printing `fmt.Fprintf(out, "%-13s %-10s %s\n", label, name, why)`. The label is `removed`, `would remove` or `kept`. The name is the key, or `agent[:4]+"…/"+key` when the answer was `unknown`.
- Total: `removed N worktrees, kept M`, or `would remove N worktrees, keep M`.
- A server error → `fmt.Fprintln(errOut, "megoocolab-runner worktrees:", err)` and `exitError{1}`.
- `Log` is `io.Discard` unless `--verbose` is not wanted; keep it `io.Discard`.

Add `newWorktreesCmd()` to `root.AddCommand` in `cmd/root.go`.

Run again, `go vet ./...` and `go build ./...`: pass.

Commit: `feat(runner): megoocolab-runner worktrees prune removes finished tasks' worktrees on demand (MC-255)`.

### Step 16. README: when worktrees are removed, `worktrees prune`, the setting

No test. In `runner/README.md`:
- Extend the **Worktrees.** bullet: a worktree is removed once its task is Done (and its followed pull request merged or closed), its question is answered or withdrawn, or it is deleted, after the retention. The removal takes its service sets, its local branch and its start-branch record. It is never removed with uncommitted changes, a stash on its branch, or a commit that is on no branch of `origin`, in no other local branch and in no merged pull request. Draft and cron folders and `~/.claude/projects/` are left alone.
- A new `### Worktrees` section under `## Use`, after `### Logs`: the passes (after connecting, on the server's word, daily), `worktree_retention_days` in `runner.json` (default 7, `0`, negative = off, kept by `login`), and `megoocolab-runner worktrees prune [--dry-run] [--older-than 7d]`. Include an example of its output, the exit codes, and the note that the pass runs `git fetch origin` in your clone.

The release note in `docs/releases/runner-vX.Y.Z.md` is written at release time (AGENTS.md, Releasing). The version doesn't change here.

Run `cd runner && go vet ./... && go test ./cmd/`: pass.

Commit: `docs(runner): when worktrees are removed and how to prune the backlog (MC-255)`.

## Requirement map

| Design requirement | Step |
|---|---|
| `worktrees/1`, `worktrees_check`, older runners left alone | 1, 2 |
| Socket sends on `worktrees.released`, only with the capability, own user | 2 |
| Inventory endpoint, answer table, privacy, 2,000 limit, 401/422 | 3 |
| Release hooks (finish, manual Done, PR merged/closed, task/project delete, question answered/withdrawn), transactional | 4 |
| `worktree_retention_days`, `login` keeps it | 5 |
| List, use lock across processes, last run, backlog fallback | 6 |
| Runs hold the lock; a run finishes an interrupted removal | 7 |
| Stash check, `branch-starts` cleanup | 8, 13 |
| Removal check: repository known, git lock, uncommitted | 9 |
| Safe commits: origin now, other local branch, merged heads, origin unreachable | 10 |
| Branch deleted with the last worktree, unsafe branch kept | 11 |
| Server unreachable or 404 removes nothing | 12, 13 |
| Retention from the later of `released_at` and last run; deleted from last run | 13 |
| Removal order with the "removing" mark, services, empty agent folder | 13 |
| Passes after welcome, on check-now, daily, no overlap, one more pass | 14 |
| Log lines once per change | 14 |
| `worktrees prune`, `--dry-run`, `--older-than`, output, exit codes | 15 |
| Docs | 16 |
| Frontend ignores the new event type | confirmed in `frontend/src/lib/realtime.ts` (no change) |

## Final verification

1. From `backend/`, the whole suite: `megoocolab-runner services run test -- uv run pytest -q -n auto`. The known flake `test_dashboard_answers_under_300ms_with_10k_tasks` may be rerun alone.
2. From `runner/`: `go vet ./... && GOOS=windows go vet ./... && go test ./...`.
3. From `frontend/`: `npx tsc --noEmit` and `npm test` (only `api-types.ts` changed).
4. By hand, with a runner built from the branch (`go build -o <tmp>/megoocolab-runner .` in `runner/`) and a backend built from the branch:
   - `megoocolab-runner worktrees prune --dry-run` against the real backlog lists every worktree with a reason, and nothing changes;
   - `megoocolab-runner worktrees prune --older-than 30d` removes a few; `git worktree list` in the clones and `docker ps -a --filter name=megoo-` before and after show only those gone;
   - finishing a task with retention 0 makes its worktree disappear within seconds (the runner log shows `worktrees: removed …`).
