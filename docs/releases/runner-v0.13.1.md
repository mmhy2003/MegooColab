`megoocolab-runner` 0.13.1 lets several tasks work on one repository at once without flagging each other's review runs.

## Update

- **Windows (Scoop):** stop the service first, then update and start it again:
  `megoocolab-runner service stop; scoop update megoocolab-runner; megoocolab-runner service start`
- **macOS and Linux:** run the install command again: `curl -fsSL https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/install.sh | sh`, then restart the service if it runs as one: `megoocolab-runner service stop && megoocolab-runner service start`.

## Fixed

- A read-only run (brainstorm, plan, review) is no longer stopped with "the repository changed" when another task starts, pushes or stashes in the same repository. Only what the run itself changed counts.
- Setting up a task branch no longer writes to the repository's shared git config: a new task branch is created without an upstream (the finish stage still sets it on push), and which branch a task started from is kept in the runner's cache. Tasks already in flight keep working.

Runner 0.13.1 works with any MegooColab server.
