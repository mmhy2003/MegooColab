# MC-384 design: bump the runner's ACP adapters so new models are offered

## Goal
The Agents page model pickers list the models and effort levels the providers have just released. The runner pins the latest stable adapters, and its `doctor` command and docs ask for the Node version the new Claude adapter needs.

## Terms
- **Adapter**: the npm ACP bridge the runner starts with `npx -y <pkg>@<version>`, either `claude-agent-acp` or `codex-acp`. Avoid calling it "agent" or "SDK".
- **Pin**: the exact adapter version in `runner/internal/adapters/adapters.go`.
- **Effort levels**: the choices of the `thought_level` config option for one model. Avoid "reasoning modes".

## Decisions
### Locked decisions
**Runner machines need Node 22.** The human chose this.

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Require Node 22** | good | good | mixed | good |
| Stay on Node 20 (older Claude pin) | mixed | mixed | good | good |
| Warn only | poor | poor | poor | good |

- **Weakest axis: risk.** A runner machine still on Node 20 can't start Claude Code runs until Node is upgraded. This is easy to undo, and `doctor` says what to do.
- **Stay on Node 20 lost** because the newest Claude models would stay out of reach, and the gap would grow with every release.
- **Warn only lost** because runs on Node 20 would fail at start with errors that are hard to understand.

### Routine choices
- Pin `@agentclientprotocol/claude-agent-acp@0.120.1` and `@agentclientprotocol/codex-acp@2.18.0`. These are the npm `latest` stable versions on 2026-12-26; previews (`0.120.2-preview.N`, `2.18.1-preview.N`) are not used. If a newer stable version is out when the work starts, take it after reading its changelog entries.
- The runner keeps learning effort levels by switching the session through each model (`efforts.levels` in `jobs/model.go`). Both adapters now also list each model's effort levels inside the model option entry (claude 0.110.0, codex 2.10.0). Reading those is deferred.
- No `CLAUDE_AGENT_ACP_PROTOCOL` is added to `claudeEnv`. The adapter defaults to `auto` and follows the protocol version the runner sends in `initialize`, which is v1 (`acp-go-sdk` v0.13.5). A real run confirms this. If it doesn't hold, add `CLAUDE_AGENT_ACP_PROTOCOL=v1` to `claudeEnv`.
- The runner ships in the next runner release, with a minor bump because the Node requirement changes. Release notes say "Node.js 22+ is now required" and name the new pins. Pushing and releasing wait for the owner's word.

## Verified facts
- The pins are on `runner/internal/adapters/adapters.go:85` (claude `0.94.0`) and `:88` (codex `2.3.0`). `adapters_test.go:74,78` asserts them.
- `MEGOO_ADAPTER_<PROGRAM>` replaces the whole command line. The value is split on whitespace, and double quotes group a segment. `claudeEnv` is still applied when the variable is set (`adapters.go`, `forOS`). So the workaround `npx -y @agentclientprotocol/claude-agent-acp@0.120.1` works as written.
- `runner/cmd/doctor.go:23,154` requires Node 20 or newer, and `doctor_test.go` uses v20.x. `runner/README.md:9` and `docs/install.md:15` say Node 20+. The root `README.md:55` already says 22+.
- Model and effort reading (`jobs/model.go`) needs:
  - a `SessionConfigOption` select in the `model` category;
  - a select in the `thought_level` category in the `SetSessionConfigOption` response after each model switch.
- After `startModel`, the runner sets Claude Code's mode to `default`, but only if the adapter advertises that mode (`adapters.ModeFor`, `manager.go`). Codex is set to `read-only` or `workspace-write`.
- The runner refuses a run with hub servers when the agent doesn't advertise HTTP MCP (`manager.go`, `mcp_http_unsupported`).
- Steering is detected from `initialize` `_meta.steering.supported` (`jobs/steer.go:53`).
- The session `_meta` for Claude Code passes `settingSources: []`, `allowedTools`, `disallowedTools` (read-only) and `plugins` (`adapters.SessionMeta`).
- Earlier docs name 0.94.0 / 2.3.0, for example `docs/superpowers/notes/2026-11-16-hub-servers-in-runs.md`. These are historical records and stay as they are.

## Changelog review (0.94.0 → 0.120.1, 2.3.0 → 2.18.0)
Each point is something the runner relies on. Each is checked in the real runs.

**Model and thought-level selectors**
- claude 0.109.0 orders the options as model, effort, fast, ultracode, mode, agent, and moves fast mode to a new "speed" category.
- claude 0.110.0 and codex 2.10.0 add per-model efforts inside the model option.
- claude 0.117.1 shows the effort Claude Code actually runs.
- The runner only looks up the `model` and `thought_level` categories, so the extra options don't affect it.
- Expected to work. The real run confirms that `thought_level` still comes back after `SetSessionConfigOption`.

**Resume**
- claude 0.119.2 and codex 2.16.0 keep the chosen model and effort when a session is resumed or loaded.
- claude 0.120.0 keeps a session alive after a failed resume.
- The runner still uses `session/resume`, else `session/load` (`jobs/session.go`).

**Steering**
- claude 0.117.0 steers at the next tool boundary instead of interrupting.
- claude 0.116.0 refuses a second writer on a held session.
- codex 2.4.0 adds an idle-steering fallback.
- The real run checks that a steer still reaches the agent and that `steer_test.go`'s behaviour still holds.

**MCP servers**
- claude 0.108.0 sends the MCP config to Claude Code over stdin.
- claude 0.111.0 drops servers Claude Code refuses.
- On ACP v2, a stdio `command` must be an absolute path. That doesn't apply while the runner speaks v1.
- The README of codex-acp lists stdio and HTTP.

**Environment and modes**
- claude 0.101.0 starts sessions in Auto mode by default. The runner's switch to `default` must still find a mode with that id.
- claude 0.106.0 stops loading the project's `.env`.
- The `claudeEnv` variables (`CLAUDE_CODE_DISABLE_BACKGROUND_TASKS`, `BASH_*_TIMEOUT_MS`) are Claude Code's own and are still passed through.

**Breaking changes**
- claude 0.103.0: deep `dist/` imports fail and the v1 bridge is removed. The runner only runs the binary, so neither affects it.
- Engines: claude `node >=22`; codex declares none.

## Architecture
These files change:
- `runner/internal/adapters/adapters.go`: the two pins.
- `runner/internal/adapters/adapters_test.go`: the asserted pins.
- `runner/cmd/doctor.go`: `nodeHint` says "Node.js 22+", and the major-version check becomes `< 22`.
- `runner/cmd/doctor_test.go`: the fake versions become v22.x, and a case shows v20.x being refused.
- `runner/README.md:9` and `docs/install.md:15`: "Node.js 22 or newer".

The release notes are written in the runner release step, not in this change.

## Error handling and edge cases
- **Node 20 machine.** `doctor` fails the Node check with the 22+ hint. A run started anyway fails at adapter start, as it did before for missing Node.
- **`default` mode not advertised by the new Claude adapter.** The runner logs nothing and leaves the session in Auto, so tool calls might not reach `session/request_permission`. The real run checks that `default` is in `availableModes`. If it isn't, this work stops and the mode mapping is reopened as a decision.
- **A model that won't switch.** It is skipped, and its levels stay unknown, as today.

## Testing
- In `runner/`, `go vet ./... && go test ./...` passes, with the updated adapter and doctor tests.
- **Real run with Claude Code** (0.120.1) on a runner with Node 22. The Agents page model picker lists the new Claude models, each with its effort levels. A per-stage model choice applies, and the run log shows `set_mode "default"` didn't fail. A read-only run is still asked before it edits. Hub MCP servers and `mcp__megoocolab` tools work. A steer during a turn reaches the agent. A resumed run keeps its model.
- **Real run with Codex** (2.18.0). Same checks for models, efforts, stage model, resume and the megoocolab MCP tool.
- Record which previously missing model now appears.

## Risks
- **Auto mode bypasses the permission policy** if `default` is gone. The real run shows it: a read-only run edits without being asked.
- **The adapter negotiates ACP v2.** The real run shows it: the session fails with `-32602` on stdio servers, or the shape of `initialize` changes.
- **Effort levels come back empty** because `thought_level` moved into model entries only. The Agents page shows the models without efforts.

## Deferred
- Reading per-model efforts from the model option entries instead of switching through every model. Reopen this if the real run shows no `thought_level` after a switch, or if learning the levels becomes slow.
- A "refresh models" action that updates `known_models` without waiting for a real run. This was raised in the task but not decided; reopen it on request.

## Out of scope
- Bumping `acp-go-sdk`.
- ACP v2 support.
- The new adapter features (ultracode, speed, rewind, cursors).
- Changing earlier design and plan docs that name the old pins.
