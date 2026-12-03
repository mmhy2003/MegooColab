# MC-256 design: parallel tasks on one repository no longer flag each other's read-only runs

## Goal

A read-only run (brainstorm, plan, step review, final review, PR review) is flagged "the repository changed" only for what that run changed. Another task starting, pushing or stashing in the same repository no longer counts. Setting up a task branch writes nothing to `<repo>/.git/config`.

## Decisions

| Topic | Decision | Why |
|---|---|---|
| Shared config in the snapshot | Compare its parsed keys and values, without `branch.<name>.*` keys of branches that aren't this task's. | A `branch.<name>.*` key only affects that branch, and a run that switches branch is already dirty. Everything else (hooks, filters, fsmonitor, includes, `core.*`, remotes, this task's branch keys) stays covered. |
| Order of the compared keys | File order, not sorted (a change from the task text). | When a key is set twice, the later value wins, so order is part of the meaning. Other tasks' writes never reorder the kept entries, so this adds no false positives. |
| Stash (your answer: own entries only) | Count only stash entries whose message names one of this task's branches. | Another task's stash is ignored, and "edit, then stash" in this run is still caught. Rejected: dropping the stash check, which would let that case go unseen. |
| Upstream of a new task branch (your answer: `--no-track`) | The runner creates the branch with `--no-track`. | Git otherwise writes `branch.<branch>.remote/merge` into the shared config. The finish stage's `git push -u origin <branch>` sets the upstream later, as today. Rejected: keeping git's upstream, which leaves a config write at branch setup. |
| Start-branch bookkeeping | Kept in the runner's cache dir, one small file per repository and branch. | Nothing is written to `.git/config`. Rejected: one shared JSON file (needs locking and grows forever; a file each is written atomically and is easy for MC-255's cleanup to remove). |
| Old `branch.*.megoocolab-*` keys | Read as a fallback when the store has no entry. Never copied, never deleted. | Tasks in flight keep working. Deleting the keys would itself write to the shared config. |
| A run changing its own worktree | Unchanged. | Working tree, ignored set, skip-worktree flags, branch ref and the task's branch tips are per-task already. |

## Architecture

Runner only (`runner/`). No server, protocol or frontend change.

**"This task's branches"** is one rule used by both the config and the stash check: a branch whose name starts with the snapshot's prefix (`megoo/<KEY>-`, which the manager already passes to `CapturePrefixed`), or the branch HEAD is on at capture. The second part covers `Capture` without a prefix.

**`runner/internal/gitstate/pin.go`, `hiddenGitFiles`**
- The shared config is no longer hashed as raw bytes. The runner runs `git config --file <common>/config -z --list` with the hardened options and its own environment, in the pinned common dir. With `--file`, git does not follow includes, so `include.path` shows up as a plain key, as the file has it.
- The output is a list of `key`, newline, `value`, NUL entries (a key without a value has no newline). An entry is dropped when its key is `branch.<name>.<variable>` and `<name>` (the text between `branch.` and the last dot) is not one of this task's branches. The rest is hashed in file order, each entry with its length.
- A missing config file hashes as `<absent>`, as today. `info/attributes`, `info/exclude` (without the `/.megoocolab/` line) and `config.worktree` are hashed as today.

**`runner/internal/gitstate/gitstate.go`, stash**
- `stashRef` is replaced by a function that lists the stash entries (`git stash list` with a format giving the commit id and the reflog subject) and keeps the ids of entries whose subject starts with `WIP on <branch>:` or `On <branch>:` for one of this task's branches. `Snapshot.stash` holds that list.
- `After` is unchanged: the run is dirty when the list differs (an own entry was added, dropped or popped).

**`runner/internal/startbranch`, the store** (new file `store.go`)
- `Remember(dir, repo, branch, res)` writes `<dir>/<sha256 of repository + NUL + branch>.json` through a temp file and a rename (dir `0700`, file `0600`). The repository part of the key is its common git dir with symlinks resolved (lower-cased on Windows), so any path into the same clone gives the same key.
- `Recall(dir, repo, branch)` reads that file. With no file, it reads the old `branch.<branch>.megoocolab-start/default/repository` keys with `git config --get`, as today.
- `Remember` no longer calls `git config`.

**`runner/internal/jobs/manager.go`** passes `<cacheRoot>/branch-starts` to `Remember` and `Recall`. Nothing else changes there.

**`runner/internal/worktree/worktree.go`, `EnsureFrom`** adds `--no-track` to `git worktree add -b <branch> <path> [<start point>]`. The two forms for a branch that already exists are unchanged.

Comments on `Snapshot`, `After` and `hiddenGitFiles` are updated to say what is compared now.

## Data and interfaces

Store file, one per repository and branch:

```json
{"repo": "/home/me/projects/app/.git", "branch": "megoo/APP-7-fix-login",
 "start": "develop", "default": "develop", "repository": "https://github.com/acme/app"}
```

`repo` and `branch` are there so a person (or MC-255's cleanup) can tell what a file belongs to. `Recall` ignores a file whose `repo` or `branch` doesn't match, or whose `start` is empty.

Go signatures that change: `startbranch.Remember(dir, repo, branch string, res Result) error` and `startbranch.Recall(dir, repo, branch string) (Result, bool)`.

## Error handling and edge cases

- **`git config --list` fails** (broken config, timeout): the capture fails, as any git failure does today. A read-only run without a before state does not start; a failed after capture is reported dirty.
- **The store can't be written**: logged in the run's log and the run goes on, as today. The start branch is then reported by this run only.
- **A store file is unreadable or damaged**: treated as no entry, and the old config keys are tried.
- **Existing branches** keep the upstream they have. Only branches created after this change start without one.
- **What a read-only run still gets flagged for**: its own config changes (`core.hooksPath`, `filter.*`, `core.fsmonitor`, `include.path`, its own `branch.<own>.*` keys, anything else that isn't another branch's key), and a stash it makes on its task branch.
- **Known limits of the stash rule**: a stash made with a forged message or from a detached HEAD is not counted. Dropping or popping another task's stash entry is not counted either; popping it changes the working tree, which is.
- **No longer noticed**: comment and whitespace edits in the shared config, which change nothing git does.
- **Still a false positive**: another run or the developer changing a shared setting that isn't a branch key while a read-only run is open (`git remote add`, `git submodule init`, Git LFS writing `lfs.<url>.access`). The runner can't tell whose change it was. **Accept** on the violation stays the answer for those.

## Testing

Go tests, written first.

`runner/internal/gitstate`:
- Snapshot of worktree A; worktree B of the same repository gets a branch with an upstream and the three `megoocolab-*` keys; snapshot of A is **not dirty**.
- B stashes a change between A's snapshots: A is not dirty. The developer's stash on another branch in the main checkout: not dirty.
- A stash made in A on its task branch (edit, then `git stash`): dirty. The existing "stash" case in `TestHiddenChangesStillCountAsDirty` stays as it is.
- Still dirty when the run changes `core.hooksPath`, a `filter.*` driver, `core.fsmonitor`, `include.path`, or its own `branch.<own>.*` key. The existing `some.key` case stays.
- Swapping the order of two values of one key is dirty.
- No stash at all is not an error; a failing git is (the existing `stashRef` test, moved to the new function).

`runner/internal/startbranch`:
- `Remember` then `Recall` round-trips start, default and repository, and leaves the repository's `.git/config` byte-for-byte unchanged.
- With no store entry, `Recall` returns the old git-config keys. With neither, it returns nothing.
- Two paths into the same clone (the main checkout and one of its worktrees) read the same entry.

`runner/internal/worktree`:
- `EnsureFrom` with the start point `origin/<branch>` creates the branch without an upstream, and `.git/config` is byte-for-byte unchanged.

`runner/internal/jobs` (end to end):
- Two runs at once on one repository cloned from an origin: a read-only run of task A is held open while a workspace run of task B starts (creating its branch from `origin/develop` and reporting its start branch), stashes a change and finishes. A ends with `git_after.dirty` false, and the repository's `.git/config` is unchanged from before B started.
- `TestRunStartsFromBranchAndReports` keeps passing: a lost report is sent again from the store.

Then `go vet ./...` and `go test ./...` in `runner/`.

## Out of scope

- Shared settings other than branch keys changed by another run (see "Still a false positive").
- Removing stale store files when a branch or worktree goes away (MC-255).
- Removing the old `megoocolab-*` keys from existing repositories, and removing the fallback read.
- Server, protocol, frontend and methodology texts. The runner version moves at release time, not on this branch.