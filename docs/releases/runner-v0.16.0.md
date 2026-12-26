`megoocolab-runner` 0.16.0 starts newer Claude Code and Codex adapters, so the model pickers on the Agents page offer the models those providers released lately.

## Update

Node.js 22 or newer is now needed (it was 20). Check with `node --version` and update Node.js first if it is older; `megoocolab-runner doctor` says so too.

- **Windows (Scoop):** stop the service first, then update and start it again:
  `megoocolab-runner service stop; scoop update megoocolab-runner; megoocolab-runner service start`
- **macOS and Linux:** run the install command again: `curl -fsSL https://raw.githubusercontent.com/mmhy2003/MegooColab/main/runner/install.sh | sh`, then restart the service if it runs as one: `megoocolab-runner service stop && megoocolab-runner service start`.

## Improved

- **Newer models are offered.** The runner now starts claude-agent-acp 0.120.1 (was 0.94.0) and codex-acp 2.18.0 (was 2.3.0). An agent's model list is refreshed on its next run.
- **`doctor` checks for Node.js 22.** It reports an older Node.js as a problem, since the new Claude Code adapter does not run on it.
