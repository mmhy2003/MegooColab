`megoocolab-runner` 0.15.0 lets OMP agents answer questions again, and lets a second agent of the same machine answer when the first one couldn't.

## Update

- **Windows (Scoop):** stop the service first, then update and start it again:
  `megoocolab-runner service stop; scoop update megoocolab-runner; megoocolab-runner service start`
- **macOS and Linux:** run the install command again: `curl -fsSL https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/install.sh | sh`, then restart the service if it runs as one: `megoocolab-runner service stop && megoocolab-runner service start`.

## New

- **The runner says why an answering run failed.** It reports a denied MegooColab tool command, with the tool's name, and a model turn that returned nothing, so the question page can show it.
- **OMP versions that can't answer are reported.** If an agent's OMP can't call MegooColab's tools in a read-only run, the runner reports it, and the agent gets no questions until its OMP version changes.

## Fixed

- **OMP agents can submit answers again.** OMP starts with the runner's own config overlay (`omp acp --config <cache>/omp/overlay.yml`), which gives it MegooColab's tools directly. Newer OMP versions offered them only through bash or `eval`, which a read-only run denies. OMP 19.8.9 or newer is needed.
- **A second agent of one machine is no longer refused.** Each agent's answering worktree for a question now gets its own branch (`megoo/<KEY>-Q<n>-<agent id, 8 characters>-<slug>`). Before, the second agent's worktree was detached and its run was refused before it started.

The failure reasons and the OMP version check show in MegooColab 0.37.0. With an older server the runner works as before.
