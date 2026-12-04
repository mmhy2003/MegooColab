`megoocolab-runner` 0.14.0 removes the worktrees of finished tasks, so they no longer pile up in its cache.

## Update

- **Windows (Scoop):** stop the service first, then update and start it again:
  `megoocolab-runner service stop; scoop update megoocolab-runner; megoocolab-runner service start`
- **macOS and Linux:** run the install command again: `curl -fsSL https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/install.sh | sh`, then restart the service if it runs as one: `megoocolab-runner service stop && megoocolab-runner service start`.

## New

- **Finished tasks' worktrees are removed.** After it connects, when the server says a task finished, and once a day, the runner asks the server which of its worktrees are still needed and removes each released one whose retention has passed. A worktree is never removed with uncommitted changes, a stash on its branch, a git lock, or a commit that is on no branch of `origin`, in no other local branch and in no merged pull request. Removing one also removes its test service containers, its local task branch and its start-branch record. What it keeps, and why, goes to the runner's log.
- **`worktree_retention_days` in `runner.json`** sets how long a released worktree is kept: 7 days by default, `0` removes it at the next pass, and a negative number turns automatic removal off. It counts from the release or the worktree's last run, whichever is later, so reopening a task reuses its worktree. `login` keeps the value.
- **`megoocolab-runner worktrees prune`** makes a pass by hand, to clear the worktrees left from before this version: `--dry-run` prints what would be removed, `--older-than 7d` sets the retention for this pass.

Automatic removal and `worktrees prune` need MegooColab 0.31.0. With an older server the runner removes nothing and works as before.
