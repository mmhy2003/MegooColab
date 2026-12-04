# MC-255: the runner removes the worktrees of finished tasks

## Goal

A task's worktree disappears from the developer's machine once the task is finished and a retention period has passed, with its service containers and its local branch, and with no manual step. A worktree that holds uncommitted work, or a commit that exists nowhere else, is never removed. `megoocolab-runner worktrees prune` clears the existing backlog under the same rules.

## Terms

- **Worktree**: the folder `<cache>/megoocolab/worktrees/<agent-id>/<KEY>` the runner made for one agent on one task or one `ask_project` question. Avoid: "checkout", "workspace".
- **Release**: the server saying a worktree is no longer needed. Avoid: "terminal state", "expired".
- **Inventory check**: the runner sends the list of worktrees it has on disk, and the server answers for each one: needed, released (when and why) or unknown. Avoid: "sync", "replay".
- **Check-now message**: the `worktrees_check` message the server pushes to a runner; it carries no data and means "run an inventory check now".
- **Retention**: the days between a release and the removal (default 7).
- **Last run**: the last time a run used a worktree on this machine.
- **Removal check**: the runner's tests before it removes a worktree: not in use, nothing uncommitted, every commit safe.
- **Safe commit**: a commit that stays reachable after the worktree and its local task branch are gone.
- **Pass**: one round of inventory check, removal checks and removals, made by the running runner or by `worktrees prune`.

## Decisions

### Locked decisions

**1. How the runner learns of a release: the server pushes, and the inventory check is the safety net.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| The runner asks (inventory check only) | good | good | good | good |
| The server pushes, with a queue replayed after hello | good | mixed | mixed | good |
| **Push, with the inventory check as safety net** | good | mixed | good | good |

- Weakest axis of the chosen option: correctness. There are two mechanisms to keep in step. The design keeps that small: the pushed message carries no data, so the inventory answer is the only source of truth and the two can't disagree.
- Inventory check only lost because the person wants the runner told within seconds of a release.
- A queue replayed after hello lost because it needs its own table (a deleted task leaves no rows behind), an acknowledgement and a cancel on reopen, and `prune` would still need the inventory endpoint.

**2. When a worktree's commits count as safe: what a branch still holds, plus a merged pull request's head.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| Only what a branch still holds | mixed | good | good | – |
| **Also accept a merged pull request's head** | good | good | mixed | – |
| Also remove the folder of local-only work, keeping the branch | mixed | mixed | mixed | – |

- Weakest axis of the chosen option: risk. For a squash-merged pull request whose branch was deleted on the host, the proof is the server's record of the merge, not a branch the runner sees on `origin`, and a wrong removal would be hard to undo. The exact commit match keeps that narrow.
- "Only what a branch still holds" lost because squash-merged tasks whose branch was deleted on the host would be kept for ever.
- "Also remove the folder of local-only work" lost because it contradicts the task's acceptance ("a worktree with unpushed work is never removed").

### Routine choices

- The pushed message says only "check now" (the person's answer). The runner answers it with a pass.
- Worktrees of `ask_project` questions (`<PROJ>-Q<n>`) are included: released once the question is answered or withdrawn (the person's answer).
- A Done task whose pull request no git connection follows is released when the task is Done (the person's answer). The removal check still applies.
- A deleted task's worktree waits the retention, counted from its last run (the person's answer).
- The retention counts from the later of the server's release time and the worktree's last run, for every kind of release. A deleted task has no release time, so only the last run counts.
- The retention is `worktree_retention_days` in `runner.json` (default 7; `0` removes at the next pass; a negative number turns the automatic removal off). `login` keeps the setting when it rewrites the file.
- The running runner makes a pass after each connection's first welcome, on every check-now message, and every 24 hours. Passes never overlap, and a request that arrives during a pass causes one more pass.
- A Done task with a followed pull request still open stays needed until that pull request is merged or closed.
- Freestyle chats need no rule of their own. A chat round is an ordinary task. A freestyle round reaches Done only through End chat (or a triggered chat ending itself), so an open chat's worktree is never released. Chats can't be deleted or archived today.
- Draft and cron folders are left alone: they have their own 30-day sweep.
- `~/.claude/projects/` transcripts are left alone.
- A folder whose agent the server doesn't know (a deleted agent, or another server's) is kept and reported as unknown.
- No note to the server about kept worktrees in this task (see Deferred). The reasons go to the runner log, and `worktrees prune --dry-run` prints all of them.
- The repository of a worktree is found from the worktree's own `.git` file and then confirmed by that repository listing the worktree. Task worktrees keep no record of their repository, and the backlog must work without one.
- "In use" is an OS file lock beside the worktree, so `prune` in another process and the running runner can't work on one worktree at once, and a crashed runner leaves no stale lock.
- The runner's version number changes at release time, not on this branch.

## Verified facts

- `discard` is the only removal, used for a broken worktree and a failed add (`runner/internal/worktree/worktree.go:128, 159, 208`).
- The worktree path is `<cacheRoot>/worktrees/<agent-id>/<task-key>` and the branch is `megoo/<task-key>-<slug>` (`worktree.go:91-92`). A second agent's worktree of the same branch is detached (`worktree.go:134-142`).
- Worktree path locks are in-process only (`worktree.go:233-267`). There is no channel between a CLI command and the running runner; `runner.pid` is written only in service mode (`runner/cmd/run.go:126-132`).
- `golang.org/x/sys` is already a dependency (`runner/go.mod`).
- `gitstate` reads a worktree only after `Pin(worktree, repo)` (`runner/internal/gitstate/pin.go:32`). `gitstate.Read` reports dirty for any `git status` entry outside `.megoocolab/`, untracked files included (`gitstate.go:212-245`). Nothing in the runner checks whether a branch is pushed.
- `branch-starts` records are never removed, and MC-256's design hands that to this task (`runner/internal/startbranch/store.go`, `docs/superpowers/specs/MC-256-design.md:98`).
- `services.CleanWorktree(ctx, dir, worktree)` removes every service set recorded for a worktree (`runner/internal/services/remove.go:77`).
- `runner.json` holds only `url` and `token`, and `login` writes a fresh file (`runner/internal/config/config.go:15-18`, `runner/cmd/login.go:29`).
- Done is a board column category; `Task.completed_at` is set while the card is in a Done column (`backend/app/tasks/service.py:357-363`).
- A pull request's state changes only in `apply_status`, which runs in the worker process (`backend/app/git/service.py:146-177`, `backend/app/git/jobs.py`). Runner sockets live only in the web process (`backend/app/runner/registry.py:1-4`).
- A task can be Done while its pull request is still open (project setting `pr_review = none`; `backend/app/workflow/finish.py:476-496`).
- A pull request without a connection keeps `state = "open"` for ever (`backend/app/git/models.py:36-48`). `TaskPullRequest.head_sha` and `merged_at` come from the host (`git/service.py:162`).
- Deleting a task is a hard delete that cascades to its runs, workflow and pull request rows (`backend/app/tasks/service.py:678`, `backend/app/agent_runs/models.py:42-50`). Task numbers and question numbers come from counters that never go back (`Project.next_task_number`, `Project.next_question_number`, `backend/app/projects/models.py:58-59`).
- A finished workflow can't be started again (`backend/app/workflow/engine.py:622`), and a card can't be moved into Done while a runner workflow is unfinished (`backend/app/workflow/board.py:32-35`). So "reopened" means the card left the Done column.
- An answering run's key is `<PROJ>-Q<n>` and it takes the ordinary worktree path (`backend/app/a2a/routing.py:281`, `runner/internal/jobs/manager.go:776-811`). A question becomes answered or withdrawn in `backend/app/a2a/service.py:344, 521, 618`.
- A freestyle round is finished only by End chat or by a triggered chat ending itself (`backend/app/chats/service.py:402, 536-546`, `backend/app/workflow/freestyle.py:157-177`). `Chat` has no deleted or archived state (`backend/app/chats/models.py`).
- The one runner HTTP endpoint authenticates a runner token inline with `bearer_token` and `resolve_bearer(scope=TokenScope.runner)` (`backend/app/images/runner_router.py:26-30`).
- The runner socket already follows user-scoped events from the database (`agents.updated`; `backend/app/runner/router.py:420-431`). Events are transactional: one is delivered only if its transaction commits (`backend/app/core/events.py`).
- A runner message the server doesn't know closes the socket with 4400, while the runner ignores server messages it doesn't know (`backend/app/runner/router.py:236-244`, `runner/internal/jobs/manager.go:307-348`).
- Agent `problems` make the agent unavailable and no screen shows them (`runner/internal/jobs/manager.go:429`), so they can't carry a "kept" note.

## Architecture

### Server

**`backend/app/runner/worktrees.py` (new)** holds the two server pieces:

- `judge(db, user, items)`: the inventory answer, computed from current data only. Nothing is stored.
- `released(db, task_ids=..., question_ids=...)`: finds the owners of the agents that have runs on those tasks or questions and publishes one `Event(type="worktrees.released", user_id=<owner>)` per owner, inside the caller's transaction. It must be called before a delete, while the runs still exist.

**Where `released` is called.** The hooks may be generous: an extra message only costs one inventory check.

- `engine.move_to_category` when the category is Done (`backend/app/workflow/engine.py:1207`): every workflow finish.
- `tasks.service.move_task` when a card enters Done by hand (`backend/app/tasks/service.py:744`).
- `git.service.apply_status` when a pull request's state becomes merged or closed.
- `tasks/removal.remove_task` and the project delete (`backend/app/projects/router.py:169`), before the delete.
- Where a question becomes answered or withdrawn (`backend/app/a2a/service.py`).

Paths without a hook (a column deleted with its tasks moved to Done, a task created in Done) are caught by the daily pass.

**The socket.** `_serve` in `backend/app/runner/router.py` gets one more case: on `worktrees.released` for the connection's user, when the connection has the capability `worktrees/1`, it sends `WorktreesCheck`. A runner that is offline gets nothing; its pass after the next connection covers it.

**The endpoint.** `POST /api/runner/worktrees/check`, in a new router registered in `backend/app/main.py`, authenticated like the image download. It calls `judge`.

### Runner

- **`runner/internal/worktree`** gains:
  - `List(cacheRoot)`: the worktree folders, as (agent id, key, path). Names must pass `safeID`, and symbolic links are skipped.
  - The **use lock**: the file `<cacheRoot>/worktrees/<agent-id>/<KEY>.lock`, held with an OS file lock. A run holds it from before `EnsureFrom` until the run ends, and touches it when it lets go, so its modification time is the last run. A removal takes it without waiting and treats "busy" as in use.
  - `Check(...)`: the removal check; it returns removable or the reason to keep.
  - `Remove(...)`: the removal, built on `discard`.
- **`runner/internal/prune` (new)**: one pass. It lists, asks the server, applies the retention, runs the removal checks and removes, and returns one result per worktree. The running runner and the CLI both call it.
- **`runner/internal/jobs`**: `drive` takes the use lock for task runs and answering runs. A new `sweepWorktrees` goroutine, started in `Serve` beside `sweepDrafts` and `sweepServices`, makes the passes. `Dispatch` handles `worktrees_check`.
- **`runner/internal/protocol`**: the message type and the capability, added to the hello.
- **`runner/internal/config`** and **`runner/cmd/login.go`**: the retention setting, kept across `login`.
- **`runner/cmd/worktrees.go` (new)**: `worktrees prune`.
- **`runner/README.md`**: the Worktrees bullet says when a worktree is removed; a new section covers `worktrees prune` and the setting. Release notes go in `docs/releases/`.

### A pass

1. List the worktrees. With none, stop.
2. Ask the server (at most 2,000 worktrees per request).
3. A worktree goes on only when the answer is `released` and its age has reached the retention. The age counts from the later of `released_at` and the last run. For a worktree that has no lock file yet (the backlog), the last run is the newest modification time of the folder and of its git admin files `HEAD`, `index` and `logs/HEAD`.
4. For each such worktree, the removal check, in this order. The first failure keeps the worktree and names the reason.
   1. **Not in use**: the use lock is free.
   2. **Its repository is known**: the worktree's `.git` file names a repository, that repository lists the worktree, and `gitstate.Pin` accepts it. A worktree someone locked on purpose (`git worktree lock`) is kept.
   3. **Nothing uncommitted**: `git status` shows nothing outside `.megoocolab/`, untracked files included and ignored files not, and no stash entry was made on its branch.
   4. **Every commit is safe**. HEAD must be one of:
      - contained in a branch that `origin` has now (one `git fetch origin` per repository per pass, checked against origin's own list of branches, so a stale local copy of a deleted branch doesn't count);
      - contained in a local branch outside `megoo/<KEY>-*`;
      - the head of a merged pull request the server named (`merged_heads`), or an ancestor of it when that commit can be fetched.
5. Remove, unless this is a dry run:
   1. mark the lock file "removing", so an interrupted removal is finished by the next pass without new checks;
   2. `services.CleanWorktree` for leftover service sets;
   3. `discard` (git's `worktree remove --force --force`, then `RemoveAll`, then `prune`);
   4. delete each local branch `megoo/<KEY>-*` that no other worktree has checked out and whose tip is safe by the same rule; a branch that isn't safe stays, with a log line;
   5. delete the `branch-starts` records of the deleted branches;
   6. delete the lock file, and the agent's folder when it is empty.

The running runner writes one line per removal to its log, and a kept worktree's reason once and again only when it changes. `prune` prints every worktree.

## Data and interfaces

**Protocol.** No database migration.

- Capability `worktrees/1`, in the runner's hello and as `WORKTREES_CAPABILITY` in `backend/app/runner/registry.py`.
- Server to runner: `{"type": "worktrees_check"}`, sent only to a runner with the capability. An older runner is never sent it and never calls the endpoint, so it is left alone.

**Inventory check.**

```
POST /api/runner/worktrees/check
Authorization: Bearer <runner token>

{"worktrees": [{"agent_id": "<uuid>", "key": "MC-12"}, {"agent_id": "<uuid>", "key": "MC-Q3"}]}

200
{"worktrees": [
  {"agent_id": "<uuid>", "key": "MC-12", "state": "released", "reason": "pr_merged",
   "released_at": "2026-11-20T10:00:00Z", "merged_heads": ["<sha>"]},
  {"agent_id": "<uuid>", "key": "MC-Q3", "state": "needed"}
]}
```

The answer has one entry per request entry, in the same order. `state` is `needed`, `released` or `unknown`. `reason` is `done`, `pr_merged`, `pr_closed`, `deleted`, `answered` or `withdrawn`. A request with more than 2,000 entries is refused with 422.

| The worktree's agent and key | Answer |
|---|---|
| The agent doesn't exist, or isn't owned by the token's user | `unknown` |
| The key is neither `<PROJ>-<n>` nor `<PROJ>-Q<n>` | `unknown` |
| The project no longer exists | `released`, `deleted`, no `released_at` |
| The task exists and its card is not in a Done column | `needed` |
| The task is Done and a followed pull request is open | `needed` |
| The task is Done and one of its runs is queued or running | `needed` |
| The task is Done otherwise | `released`: `pr_merged` when a pull request is merged, else `pr_closed` when a followed one is closed, else `done`. `released_at` is the latest of `completed_at` and the pull requests' merge or close times. `merged_heads` lists the `head_sha` of the merged, followed pull requests. |
| No task has that number, and it is below the project's counter | `released`, `deleted`, no `released_at` |
| The number is at or above the counter | `unknown` |
| The question is answered or withdrawn | `released`, `answered` or `withdrawn`, with its time |
| The question is still open | `needed` |
| No question has that number, and it is below the project's counter | `released`, `deleted`, no `released_at` |

The answer tells nothing the person couldn't already see: an existing task or question is judged only when that agent has a run on it, and a deleted one only when the agent is bound to the project or has run in it. Otherwise the answer is `unknown`.

**Runner config** (`runner.json`): `"worktree_retention_days": 7`, optional.

**CLI.**

```
megoocolab-runner worktrees prune [--dry-run] [--older-than 7d]
```

- `--older-than` replaces the retention for this pass (`7d`, `36h`, `0d`). Its default is the configured retention, or 7 days when the automatic removal is off.
- `--dry-run` runs every check, the fetch included, and removes nothing.
- It prints one line per worktree and a total, for example:

```
removed  MC-212  pull request merged 2026-11-20
kept     MC-240  uncommitted changes
kept     MC-251  still needed
kept     HLW-88  3 commits are not on origin
kept     1f0c…/X-1  unknown to the server
removed 210 worktrees, kept 117
```

- It exits 0 when the pass ran, also with kept worktrees, and 1 when it could not ask the server.

**Runner files.** `<cacheRoot>/worktrees/<agent-id>/<KEY>.lock` is new. Nothing else in the cache layout changes.

## Error handling and edge cases

- **The server can't be reached, or it is older and answers 404**: the pass removes nothing. The running runner logs it once and tries again at the next trigger; `prune` exits 1.
- **`origin` can't be reached, or the repository has no `origin`**: only the other two proofs of a safe commit count. A worktree that needs `origin` is kept with "origin unreachable" and tried again at the next pass.
- **A task reopened between the answer and the removal**: every removal follows an answer from the same pass, and a run that starts meanwhile holds the use lock. A run that starts while a removal is under way waits for it and then gets a fresh worktree.
- **Several agents with a worktree of one task**: each is judged alone. The local branch goes with the last worktree that has it checked out.
- **A detached worktree** (a reviewer's): HEAD is checked like any other; there is no branch of its own to delete.
- **A worktree with no commits of its own** (a read-only run, an answering run): HEAD is on `origin` already, so it passes.
- **A broken worktree** (no `.git` file, an interrupted add): kept with "repository not found". The next run's `Ensure` repairs or recreates it, as today.
- **A removal that fails part-way** (a file held open on Windows): reported as "could not remove", and finished by the next pass through the "removing" mark.
- **A deleted project whose key is used again**: the old worktree is judged against the new project's task with the same number. It is then kept, or released and removed only if the removal check passes, so no work is lost either way.
- **An agent moved to another machine**: the old machine still asks for it, because the answer goes by the agent's owner, not by the machine.
- **Many releases at once** (a sprint closed): the messages collapse into at most one waiting pass.

## Testing

**Go** (`runner/`, with real git repositories in temp folders and the fake server in `runner/internal/testserver`):

- A released, clean, pushed worktree past its retention is removed, with its branch, its `branch-starts` record and its lock file.
- Uncommitted changes, an untracked file, or a stash on its branch: kept, with the reason. An ignored file alone doesn't keep it.
- Commits that are not on `origin`: kept. A remote branch deleted since the last fetch doesn't count as pushed.
- HEAD contained in another local branch: removed.
- HEAD equal to a `merged_heads` commit, with the remote branch gone: removed. A different commit: kept.
- `origin` unreachable: kept, and removed by a later pass once it answers.
- In use by a run (the use lock held): kept. The lock also holds between two processes.
- Retention not reached: kept. The retention counts from the later of `released_at` and the last run; a deleted task counts from the last run.
- A task reopened: the next answer says `needed`, and nothing is removed.
- `needed` and `unknown` answers, and a server that answers 404: nothing is removed.
- Leftover service sets are removed with the worktree (`runner/internal/fakedocker`).
- Two worktrees of one branch: the branch goes with the second.
- An interrupted removal is finished by the next pass.
- `prune --dry-run` removes nothing and prints what it would do; `--older-than` replaces the retention; the output lines and the exit codes.
- A `worktrees_check` message starts a pass; messages during a pass cause exactly one more.
- A run takes and frees the use lock, and touching it sets the last run.
- `login` keeps `worktree_retention_days`; a missing setting is 7; a negative one makes no automatic pass.
- The hello lists `worktrees/1` (`runner/internal/protocol/protocol_test.go`).

**Backend** (`backend/tests/runner/`):

- `judge`: one test per row of the answer table, including a production fix with two pull requests, a pull request without a connection, and the privacy rule.
- The endpoint: 401 without a runner token, 422 over 2,000 entries, the answer's order.
- `worktrees.released` is published on Done with the pull request merged, on a pull request closed, on a workflow finishing with no pull request, on a manual move into Done, on a task delete, on a project delete, and on a question answered or withdrawn; and only when the transaction commits.
- The socket sends `worktrees_check` to a runner with `worktrees/1`, and nothing to a runner without it or to another user's runner.
- After a reconnect, a release that happened while the runner was away shows in the inventory answer (the replay).

**By hand**, with a runner built from the branch: `worktrees prune --dry-run` against the real backlog, then a real prune of a few worktrees, with `git worktree list` and `docker ps` checked before and after.

## Risks

- **A wrong "safe" verdict deletes a commit.** It would show as a branch that can't be found after a removal. The check asks `origin` at removal time and trusts no stale ref; the pull request proof needs the exact commit.
- **The fetch updates the repository's remote-tracking refs** in the developer's clone. The runner already fetches there for start branches, but this fetch is wider. It would show as a clone whose `origin/*` refs move without the developer fetching.
- **A stuck git or Docker command stalls a pass.** Every step is bounded (gitstate's timeouts, two minutes for services), and a pass never blocks a run from starting on another worktree.
- **A pass on the backlog is slow** (327 worktrees, removing about 140 GB). It runs in the background in the runner; `prune` prints as it goes.
- **Work that is only local is kept for ever**: the "keep the branch" finishing option, a freestyle chat that committed, a pull request closed with its branch deleted. These stay on disk by design, and `prune --dry-run` lists them with the reason.
- **A new event type reaches the user's browser sockets** like every user-scoped event. The plan confirms the frontend ignores a type it doesn't know.
- **A run for a task whose worktree was already removed** starts a new local branch from the start branch, even when `origin` still has the old one. A finished workflow can't run again, so this needs a task run outside a workflow; it would show as a rejected push.

## Deferred

- **Telling the server why a worktree was kept**, and showing it on the Runner tab. Reopen when people ask why a worktree is still there and the runner log isn't enough.
- **Removing the folder of local-only work while keeping its branch.** Reopen when the worktrees kept for unpushed commits take real disk.
- **Folders of unknown agents** (deleted agents, another server's). Reopen when `prune` reports many of them.
- **Tasks that never reach Done** (abandoned in the backlog, a paused round of an ended workflow chat). Reopen with a rule for stale tasks.
- **Starting a recreated worktree from origin's task branch.** Reopen if a task ever runs again after its worktree was removed.

## Out of scope

- Draft and cron folders, and their sweeps.
- `~/.claude/projects/` transcripts and the runner's run logs.
- Any screen in the web app.
- A server-side or per-project retention setting.
- A durable queue of releases on the server.
