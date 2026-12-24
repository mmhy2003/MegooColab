# MC-367 plan: questions are answered again on a machine with an OMP agent and a second agent

## Goal

A question to a project whose machine runs an OMP agent and a Claude Code agent is answered by an agent, and a question that still fails shows what each run did.

## Architecture

The runner gives every answering worktree its own branch (`megoo/<KEY>-Q<n>-<agent id, 8 chars>-<slug>`), starts OMP with a runner-owned overlay (`--config <cache>/omp/overlay.yml`) so MegooColab's tools are direct tools, and reports why an answering run gave no answer (`tool_denied:<path>`, `model_error`). It also learns from a denied indirect call that this OMP version can't answer and tells a server that asked (`agent_status.read_only_tools: false`). The backend treats four pre-start refusals as system retries, keeps one entry per ended run in `Question.tries` (with `counted`), skips agents that can't answer, and returns a run log the question page draws. My agents draws each agent's problems.

## File map

**Runner (`runner/`)**
- `internal/adapters/adapters.go`: `Spec.Files`, `Spec.WriteFiles`, OMP overlay and `--config`, rewritten OMP note; `forOS` takes `cacheRoot`.
- `internal/adapters/omp.go`: `OmpMinVersion = "19.8.9"`, `OmpVersionOf`, `OmpReadOnlyProblem`.
- `internal/jobs/adapter.go`: `startAdapter` writes `spec.Files` first.
- `internal/jobs/omp_live_test.go` (new, build tag `omp_live`): the live check with real OMP.
- `internal/worktree/worktree.go`: `EnsureFrom(..., title, tag string, startPoint)`, `AgentTag`.
- `internal/jobs/manager.go`: answering tag; denial callback; `tool_denied` / `model_error`; OMP mark; `reportAvailability`; welcome flag.
- `internal/acpclient/client.go`: `WithIndirectMcpDenied`, `Active()`.
- `internal/protocol/protocol.go`: `Welcome.ReadOnlyToolsReport`, `AgentStatus.ReadOnlyTools`, `AgentAvailability.ReadOnlyTools`.
- `internal/fakeagent/{main.go,scenario.go}`: `eval` step, `--version`, `--scenario-var`.
- Tests: `internal/adapters/*_test.go`, `internal/worktree/worktree_test.go`, `internal/jobs/answer_branch_test.go` (new), `internal/jobs/answer_reasons_test.go` (new), `internal/jobs/omp_mark_test.go` (new), `internal/acpclient/client_test.go`, and the callers of `EnsureFrom` (`internal/prune/prune_test.go`, `internal/jobs/worktrees_test.go`, `cmd/worktrees_test.go`).

**Backend (`backend/`)**
- `app/runner/protocol.py`: `AgentStatus.read_only_tools`, `Welcome.read_only_tools_report`.
- `app/runner/registry.py`: `RunnerConn.answers_blocked`, `set_availability(..., read_only_tools)`, `registry.answers_blocked`.
- `app/runner/router.py`: `_apply_reports` passes `read_only_tools`.
- `app/agent_runs/service.py`: `model_error` code, `TOOL_DENIED_REASONS` kept on completed answering runs.
- `app/a2a/routing.py`: `PRE_START_FAILURES` in `SYSTEM_FAILURES`, `record_entry`, `counted_tries`, entries in `on_answer_run_finished`, blocked agents skipped.
- `app/a2a/service.py`, `app/a2a/schemas.py`: run log, sentences, new reason texts.
- `app/agents/service.py`, `app/agents/schemas.py`: `answers_blocked`.
- Tests: `tests/runner/test_runner_ws.py`, `tests/a2a/test_routing.py`, `tests/a2a/test_run_reasons.py` (new), `tests/a2a/test_run_log.py` (new), `tests/a2a/test_resend.py`, `tests/agents/test_agents.py`.

**Web app (`frontend/`)**
- `src/lib/api-types.ts` (generated), `src/lib/questions.ts` (`SYSTEM_RETRY_CAP`), `src/components/questions/RunLog.tsx` (new), `QuestionView.tsx`, `src/components/agents/AgentsTab.tsx`, their vitest files.
- `e2e/helpers/runner.ts`, `e2e/questions-two-agents.spec.ts` (new), `e2e/questions-resend.spec.ts`.

**Docs**: `docs/brd.md`, `runner/README.md` (only if it describes how OMP is started).

## Contracts used across steps

**Overlay** (`adapters.OmpOverlay`), written to `adapters.OmpOverlayPath(cacheRoot) = <cacheRoot>/omp/overlay.yml`:
```yaml
tools:
  commands: false
mcp:
  namespaceThreshold: 0
```
OMP args: `["acp", "--approval-mode", "write", "--config", <absolute overlay path>]`. `For()` uses `cacheRoot = filepath.Join(os.UserCacheDir(), "megoocolab")`, the runner's cache root.

**Runner codes**: `run_finished` `{outcome: "completed", error: "tool_denied:eval" | "tool_denied:mcp-megoocolab"}`; `{outcome: "failed", error: "model_error"}`.

**Runner protocol**: `Welcome.ReadOnlyToolsReport bool json:"read_only_tools_report,omitempty"`; `AgentStatus.ReadOnlyTools *bool json:"read_only_tools,omitempty"`; `AgentAvailability.ReadOnlyTools *bool json:"read_only_tools,omitempty"` (never set in hello).

**Problem text**: `adapters.OmpReadOnlyProblem(v) = "OMP " + v + " can't call MegooColab tools in read-only runs"`.

**Question.tries entry**: `{"agent_id": str, "outcome": "failed"|"no_answer"|"stopped"|"rejected"|"violation"|"system", "reason": str|None, "detail": str|None, "counted": bool}`. Missing `counted` reads as `True`.

**`QuestionOut.run_log`**: `list[RunLogEntry]`, `RunLogEntry = {agent: str, program: str | None, text: str, counted: bool, retry: int | None}`.

**Sentences** (`service.entry_sentence(entry, agent_model)`):

| outcome / reason | text |
|---|---|
| `no_answer`, reason `tool_denied:<p>` | `Couldn't call MegooColab's tools (<p> denied).` |
| `no_answer` otherwise | `Ended without submitting an answer.` |
| `failed`, `model_error` | `Its model returned nothing (<detail, or "its program's default model">).` |
| `failed`, other reason | `Failed (<reason>).`; no reason: `Failed.` |
| `system`, `git_state_unreadable` | `Refused before starting: the worktree's git state could not be checked.` |
| `system`, `worktree_failed` | `Refused before starting: the worktree could not be prepared.` |
| `system`, `files_failed` | `Refused before starting: the run's files could not be written.` |
| `system`, `adapter_start_failed` | `Refused before starting: the agent's program could not be started.` |
| `system`, other | `The runner dropped the run.` |
| `stopped` | `Was stopped by its owner.` |
| `rejected` | `Had its draft rejected.` |
| `violation` | `Changed files in a read-only session.` |

## Steps

### 1. OMP starts with the runner's overlay
Files: `runner/internal/adapters/adapters.go`, `runner/internal/adapters/adapters_test.go`, `runner/internal/adapters/omp_test.go`, `runner/internal/jobs/adapter.go`, `runner/internal/jobs/adapter_test.go` (new).

1. Tests first:
   - `omp_test.go` `TestForOmpStartsAcpAskingForCommands`: `forOS(goos, Omp, noEnv, okLook, cache)` gives Args `["acp","--approval-mode","write","--config", filepath.Join(cache,"omp","overlay.yml")]`, and `Files == []File{{Path: that path, Content: OmpOverlay}}`; the path is absolute.
   - `TestForOmpOverride`: with `MEGOO_ADAPTER_OMP` set, no `--config` and no `Files`.
   - `adapters_test.go`: Claude Code and Codex specs have no `Files`; update every `forOS` call to pass a `t.TempDir()` cache.
   - `TestOmpOverlayContent`: `OmpOverlay == "tools:\n  commands: false\nmcp:\n  namespaceThreshold: 0\n"`.
   - `TestSpecWriteFiles`: `WriteFiles` creates the missing directory and writes each file; it writes again over an older content.
   - `jobs/adapter_test.go` `TestStartAdapterFailsWhenItsFilesCannotBeWritten`: a spec whose file path is under a regular file gives an error and starts nothing.
2. Run `cd runner && go test ./internal/adapters/ ./internal/jobs/ -run 'Omp|Spec|Overlay|StartAdapter|DefaultSpecs'`. Expect compile failures (`File`, `WriteFiles`, `OmpOverlay`, the new parameter).
3. Implement: `type File struct{ Path, Content string }`, `Spec.Files []File`, `func (s Spec) WriteFiles() error` (MkdirAll of the dir 0o755, WriteFile 0o644), `const OmpOverlay`, `func OmpOverlayPath(cacheRoot string) string`. `forOS(goos, program, getenv, lookPath, cacheRoot string)`; `For` gets the cache root from `os.UserCacheDir()` + `megoocolab` (an error is returned as `adapters: cannot find the cache directory: ...`). In `startAdapter`, first `spec.WriteFiles()`; its error is `cannot write the adapter's files: %w`, so `drive` reports `adapter_start_failed` and `ProbeCapabilities` returns it. Keep the old note for now (step 2 rewrites it).
4. Run the same command plus `go vet ./...`, then `go test ./internal/jobs/ ./internal/spike/`. All pass.
5. Commit `feat(runner): OMP starts with the runner's own config overlay, which gives it MegooColab's tools directly (MC-367)`.

### 2. Live check with real OMP; note and minimum version
Files: `runner/internal/jobs/omp_live_test.go` (new, `//go:build omp_live`), `runner/internal/adapters/adapters.go` (note), `runner/internal/adapters/omp.go`, `runner/internal/adapters/omp_test.go`, `runner/internal/jobs/manager_test.go`.

1. Write `TestLiveOmpCallsMegooColabToolsDirectly` (package `jobs`, skipped unless `omp` is on the PATH). It runs a minimal streamable-HTTP MCP server in `httptest`: POST JSON-RPC `initialize` (echo the client's `protocolVersion`, `capabilities: {tools: {}}`), `notifications/initialized` (202), `tools/list` (14 tools: `submit_answer` with `inputSchema {type: object, properties: {answer_md: {type: string}}, required: [answer_md]}`, `kb_search`, and `tool_01`…`tool_12`), `tools/call` (records the name and arguments, returns `{content: [{type: text, text: "ok"}]}`); GET answers 405. With `t.Setenv("MEGOO_ADAPTER_OMP", "")`, a `Manager` with a collector `send` (as `internal/spike/spike.go` does), a welcome with one `omp` agent bound to a fresh git repo (`gitRepo(t)`), and a `RunStart{Policy: "read_only", Role: "answer", Task.Key: "MEG-Q1", Mcp: {URL: srv.URL + "/mcp", Token: "t"}, Prompt: "Call the MegooColab tool submit_answer with answer_md set to \"live check\". Do nothing else."}`. Assert: `submit_answer` was called; no `permission` update was denied; `run_finished` is `completed` with no error. Log every update with `t.Log`. With `MEGOO_LIVE_OMP_BAD_MODEL=<model id>`, a second subtest runs the same with `WelcomeAgent.Model` set to it and logs the updates and `run_finished`: that is the record of a failing model call over ACP.
2. Run `cd runner && go test -tags omp_live -run TestLiveOmp -v ./internal/jobs/` with OMP 19.8.9 (`omp --version`). **If `submit_answer` is not called, or the model asks for `mcp-megoocolab` / `eval`, stop the build and ask the human with `ask_human`: the overlay does not give direct tools.** Note in the commit body what the failing-model run sent (or that none could be produced on this machine).
3. Then: rewrite the note above the OMP spec in `adapters.go` for the checked version (approval mode `write` approves MCP tools by itself; the overlay turns the tool commands and the MCP namespace off so MegooColab's tools are direct tools; checked with omp 19.8.9). Set `OmpMinVersion = "19.8.9"` (comment: the oldest OMP checked with the overlay). Update `omp_test.go` (`TestOmpProblemTooOld` with `19.8.8` → `"OMP 19.8.9 or newer is needed"`, `TestOmpProblemFine` values ≥ 19.8.9, `TestOmpProblemNotFound` / `UnreadableVersion` / `PowerShellShimOnly` inputs) and `manager_test.go` `TestProbeOmpTooOld` / `TestProbeOmpVersion*` version strings.
4. Run `go test ./internal/adapters/ ./internal/jobs/ -run 'Omp'` and `go vet ./...`: pass. `go test ./...` without the tag skips the live file.
5. Commit `test(runner): a live check that OMP 19.8.9 calls MegooColab's tools directly with the overlay; OMP 19.8.9 is the oldest supported (MC-367)`.

### 3. Each answering worktree gets its own branch
Files: `runner/internal/worktree/worktree.go`, `runner/internal/worktree/worktree_test.go`, `runner/internal/jobs/manager.go`, `runner/internal/jobs/answer_branch_test.go` (new), callers of `EnsureFrom` in `internal/prune/prune_test.go`, `internal/jobs/worktrees_test.go`, `cmd/worktrees_test.go`.

1. Tests first:
   - `worktree_test.go` `TestAgentTag`: `AgentTag("b018a389-7134-...") == "b018a389"`, `AgentTag("AB_c") == "ab-c"`.
   - `TestEnsureWithTagNamesTheBranch`: `EnsureFrom(..., "MEG-Q3", "Which header?", "agent1ab", nil)` gives branch `megoo/MEG-Q3-agent1ab-which-header`.
   - `TestEnsureSecondAgentGetsADetachedWorktree` stays as is (tag "").
   - `answer_branch_test.go` (helper: a welcome with two `claude_code` agents `agent-1aaaaaaa` and `agent-2bbbbbbb` bound to the same repo, built like `welcomeAs`):
     - `TestTwoAgentsOfOneCloneAnswerTheSameQuestion`: run `q1` (agent 1, `MEG-Q1`, `read_only`, `Role: "answer"`) finishes `completed`; then run `q2` (agent 2, same key) finishes `completed` without `git_state_unreadable`; each worktree's `git rev-parse --abbrev-ref HEAD` is `megoo/MEG-Q1-agent-1a-…` and `megoo/MEG-Q1-agent-2b-…` respectively.
     - `TestReviewerSecondWorktreeOfATaskBranchIsStillDetached`: agent 1 runs `workspace` on `MEG-7`; agent 2 runs `workspace` on `MEG-7` (role `pr_review`) and completes; its worktree is detached.
     - `TestAnsweringWorktreeOnTheOldBranchIsReused`: create agent 1's worktree with `worktree.EnsureFrom(..., "MEG-Q2", "Do the thing", "", nil)` (old name), then an answering run on `MEG-Q2` completes in that same path, on the old branch.
2. Run `cd runner && go test ./internal/worktree/ ./internal/jobs/ -run 'AgentTag|EnsureWithTag|TwoAgents|Reviewer|OldBranch'`. Expect compile failure, then the two-agent test fails with `git_state_unreadable`.
3. Implement `EnsureFrom(ctx, logw, repo, cacheRoot, agentID, taskKey, title, tag string, startPoint)`: branch `megoo/<key>-` + (`tag + "-"` when tag ≠ "") + `Slug(title)`. `Ensure` passes `""`. `func AgentTag(agentID string) string` = `Slug` of the first 8 characters. In `drive`, `tag := ""; if rs.Role == "answer" { tag = worktree.AgentTag(rs.AgentID) }`. `taskBranchPrefix` stays `megoo/<key>-`. Update the other callers with `""`.
4. Run the same tests plus `go test ./internal/prune/ ./cmd/ ./internal/spike/` and `go vet ./...`: pass.
5. Commit `fix(runner): every agent's answering worktree for a question gets its own branch, so a second agent is no longer refused (MC-367)`.

### 4. The fake agent can ask for an eval, report a version and take its scenario per program
Files: `runner/internal/fakeagent/scenario.go`, `runner/internal/fakeagent/main.go`, `runner/internal/fakeagent/fakeagent_test.go`.

1. Tests first in `fakeagent_test.go`:
   - `TestEvalStepAsksAsAnExecuteWithCode`: step `{"eval": {"code": "megoocolab.submit_answer({})"}}` sends a `tool_call` and a permission request of kind `execute`, title `eval`, raw input `{"code": ...}` and no `command`; the report's step outcome is `allowed`/`rejected` as answered.
   - `TestVersionFlag`: running the binary with `--version` prints `fakeagent <FAKEAGENT_VERSION or 0.0.0>` and exits 0.
   - `TestScenarioVar`: with `--scenario-var FAKEAGENT_SCENARIO_OMP`, the steps come from that variable, not `FAKEAGENT_SCENARIO`.
2. Run `cd runner && go test ./internal/fakeagent/`: fails.
3. Implement `EvalStep{Code string json:"code"}`, `Step.Eval *EvalStep json:"eval,omitempty"`, `typeName` `"eval"`, the step via `a.permissioned(ctx, sid, acp.ToolKindExecute, "eval", nil, map[string]any{"code": code})`; in `main`, `--version` before anything else; `loadScenario` reads the variable named after `--scenario-var` when given.
4. Run again plus `go vet ./...`: pass.
5. Commit `test(runner): the fake agent asks for an eval, reports a version and takes its scenario from a named variable (MC-367)`.

### 5. An answering run says why it gave no answer
Files: `runner/internal/acpclient/client.go`, `runner/internal/acpclient/client_test.go`, `runner/internal/jobs/manager.go`, `runner/internal/jobs/answer_reasons_test.go` (new).

1. Tests first:
   - `client_test.go` `TestIndirectMcpDenialIsReported`: with `WithIndirectMcpDenied(f)` and the read-only policy, a denied execute `mcp-megoocolab submit_answer --answer_md x` calls `f("mcp-megoocolab")`; a denied execute with no command and raw input `{"code": "await megoocolab.submit_answer({})"}` calls `f("eval")`; a denied `rm -rf x` and an eval whose code doesn't name `megoocolab.` call nothing; an allowed call never calls `f`. The emitted permission data never holds the command or code beyond today's display title.
   - `TestActive`: false after `New`; true after a non-blank message chunk, a plan, a tool_call or a tool_call_update; false for updates while replaying.
   - `answer_reasons_test.go`: `TestDeniedMcpCommandGivesToolDenied` (scenario `[{"exec":{"command":"mcp-megoocolab submit_answer"}},{"say":"done"}]`, read-only, role `answer` → `completed`, error `tool_denied:mcp-megoocolab`); `TestDeniedEvalGivesToolDenied` (eval step → `tool_denied:eval`); `TestOtherDeniedCommandGivesNoReason` (`exec rm -rf x` → completed, no error); `TestEmptyAnsweringTurnIsModelError` (scenario `[]`, role `answer` → `failed`, `model_error`); `TestEmptyTurnOfAnotherRoleCompletes` (scenario `[]`, role `brainstorm`, read-only → completed, no error).
2. Run `cd runner && go test ./internal/acpclient/ ./internal/jobs/ -run 'Indirect|Active|ToolDenied|NoReason|ModelError|EmptyTurn'`: fails.
3. Implement per the "Step 5" section of the plan below.
4. Run again plus `go test ./internal/jobs/ ./internal/acpclient/` and `go vet ./...`: pass.
5. Commit `feat(runner): an answering run reports a denied MegooColab tool command and an empty model turn (MC-367)`.

### 6. The runner learns that an OMP version can't answer and tells the server
Files: `runner/internal/protocol/protocol.go`, `runner/internal/protocol/protocol_test.go`, `runner/internal/adapters/omp.go`, `runner/internal/adapters/omp_test.go`, `runner/internal/jobs/manager.go`, `runner/internal/jobs/omp_mark_test.go` (new).

See the "Step 6" section below for the full detail.

### 7. The server records agents that can't answer and stops routing questions to them
See the "Step 7" section below.

### 8. Pre-start refusals are system retries, and the reasons are kept
See the "Step 8" section below.

### 9. Every ended run is an entry of the question, tries and system retries apart
See the "Step 9" section below.

### 10. The question returns its run log and the new reasons
See the "Step 10" section below.

### 11. The question page shows what each run did
See the "Step 11" section below.

### 12. My agents shows each agent's problems
See the "Step 12" section below.

### 13. End to end: two agents of one clone answer a question
See the "Step 13" section below.

### 14. Docs: the new routing rules
See the "Step 14" section below.

---

## Step 5 (full detail)

`acpclient`:
- `const IndirectEval = "eval"`, `IndirectCommand = "mcp-megoocolab"`.
- `func WithIndirectMcpDenied(f func(path string)) Option` stores `c.onIndirectDenied`.
- `func indirectMcpPath(kind acp.ToolKind, command string, rawInput any) string`: for `kind == execute`: `strings.HasPrefix(strings.TrimSpace(command), "mcp-megoocolab")` (followed by end or whitespace) → `IndirectCommand`; `command == ""` and the raw input's `code` string contains `"megoocolab."` → `IndirectEval`; else `""`.
- In `RequestPermission`, after the final decision and after `c.mu.Unlock()`: when `!d.Allow` and the path is not "" and the callback is set, call it with the path only.
- `c.active bool`, set under `c.mu` in `SessionUpdate` (not while replaying) on a non-blank message chunk, a plan, a tool call and a tool call update. `func (c *Client) Active() bool`.

`jobs/manager.go`:
- `run.deniedPath string` (guarded by `r.mu`), `func (r *run) denied() string`.
- In `drive`, `opts = append(opts, acpclient.WithIndirectMcpDenied(func(p string) { r.mu.Lock(); if r.deniedPath == "" { r.deniedPath = p }; r.mu.Unlock(); m.onIndirectDenied(agent, kind) }))`. In this step `onIndirectDenied` is an empty method (step 6 fills it).
- `completed := func() (string, string) { if kind == policy.ReadOnly { if p := r.denied(); p != "" { return "completed", "tool_denied:" + p } }; return "completed", "" }`.
- `case acp.StopReasonEndTurn:` first `if rs.Role == "answer" && !client.Active() { return fail("model_error", errors.New("the agent's turn ended with no message, tool call or plan")) }`, then `return completed()`. The read-only "cancelled by the agent" case also returns `completed()`.

## Step 6 (full detail)

1. Tests first:
   - `protocol_test.go`: `Welcome` decodes `read_only_tools_report`; an `AgentStatus` with `ReadOnlyTools` nil marshals without the field, with `false` as `"read_only_tools":false`; `NewHello` agents never carry it.
   - `omp_test.go`: `OmpVersionOf("omp v19.8.9 (bun)\n") == "19.8.9"`, `OmpVersionOf("weird") == "weird"` (trimmed, at most 40 characters); `OmpReadOnlyProblem("19.8.9") == "OMP 19.8.9 can't call MegooColab tools in read-only runs"`.
   - `omp_mark_test.go` (env with `welcomeAs(…, "omp")`, `MEGOO_ADAPTER_OMP` = the fake agent, `m.RunVersion` stubbed to return a version the test changes):
     - `TestDeniedIndirectCallMarksOmpAfterAWelcomeThatAsked`: welcome with `ReadOnlyToolsReport: true`; a read-only answering run with an eval step → an `agent_status` frame for `agent-1` with `available: true`, the problem `OMP 19.8.9 can't call MegooColab tools in read-only runs` and `read_only_tools: false`.
     - `TestNoMarkWithoutTheWelcomeFlag`: same without the flag → no `agent_status` with `read_only_tools`, no such problem.
     - `TestMarkClearedWhenTheVersionChanges`: after the mark, the stub returns `19.9.0` and a new welcome arrives → `agent_status` without the problem and without `read_only_tools`.
     - `TestHelloNeverCarriesTheMark`: `m.Probe()` after a mark has no `ReadOnlyTools` and no such problem.
     - `TestWorkspaceRunDoesNotMark`: a denied eval in a `workspace` run marks nothing.
2. Run `cd runner && go test ./internal/protocol/ ./internal/adapters/ ./internal/jobs/ -run 'ReadOnlyTools|OmpVersionOf|OmpReadOnly|Mark|Hello'`: fails.
3. Implement:
   - protocol: the three fields from "Contracts".
   - adapters: `OmpVersionOf`, `OmpReadOnlyProblem`.
   - manager: fields `roReport bool` and `ompBlocked string` (the raw `--version` output marked), under `m.mu`. `func (m *Manager) ompVersionOut() (string, bool)`: the program is `adapters.For(adapters.Omp)`'s `Command`; resolve it with `m.LookPath` when it is not absolute; `m.version(path)`. `onIndirectDenied(agent, kind)`: only for `agent.Program == adapters.Omp && kind == policy.ReadOnly`; set `ompBlocked` to the current output; if it changed, `go m.reportAvailability()`.
   - `HandleWelcome` stores `w.ReadOnlyToolsReport` in `m.roReport`, then calls `m.reportAvailability()`, the old loop moved into it, sending `AgentStatus` with `ReadOnlyTools` copied from the availability.
   - `probe(mark bool)`: `Available` is computed from the problems before the mark; for an OMP agent with `mark && m.roReport && m.ompBlocked != ""`: if the current output differs (or can't be read), clear `ompBlocked`; else append `OmpReadOnlyProblem(OmpVersionOf(out))` and set `ReadOnlyTools` to a pointer to false. `Probe()` (hello) calls `probe(false)`; `reportAvailability` calls `probe(true)`. `availabilityKey` includes `ReadOnlyTools`.
4. Run again plus `go test ./internal/jobs/ ./internal/protocol/ ./internal/conn/` and `go vet ./...`: pass.
5. Commit `feat(runner): an OMP version that can't call MegooColab's tools in read-only runs is reported for its agents (MC-367)`.

## Step 7 (full detail)

Files: `backend/app/runner/protocol.py`, `backend/app/runner/registry.py`, `backend/app/runner/router.py`, `backend/app/a2a/routing.py`, `backend/app/agents/service.py`, `backend/app/agents/schemas.py`, tests `backend/tests/runner/test_runner_ws.py`, `backend/tests/a2a/test_routing.py`, `backend/tests/agents/test_agents.py`.

1. Tests first:
   - `test_runner_ws.py`: `test_welcome_asks_for_read_only_tools_reports` (the welcome JSON has `"read_only_tools_report": true`); `test_agent_status_read_only_tools_false_blocks_answers` (after `agent_status {available: true, problems: [...], read_only_tools: false}`, `registry.answers_blocked(agent_id)` is True; a later `agent_status` without the field makes it False); `test_hello_agent_report_refuses_read_only_tools` (the field in a hello agent is a protocol error, as today for unknown fields).
   - `test_routing.py`: `test_routing_skips_an_agent_that_cannot_answer` (two agents online, the first blocked: the run goes to the second); `test_blocked_agent_is_taken_again_after_a_new_status` (one agent, blocked: the question stays `queued`, not `needs_human`; after `set_availability` without the flag and `route_queued`, it is routed to it); `agent_state` of a blocked agent is `"offline"`.
   - `test_agents.py`: `/api/agents/mine` has `answers_blocked` false, and true while the agent's connection blocks it.
2. Run `cd backend && megoocolab-runner services run test -- uv run pytest tests/runner/test_runner_ws.py tests/a2a/test_routing.py tests/agents/test_agents.py -q -n auto`: the new tests fail.
3. Implement: `AgentStatus.read_only_tools: bool | None = None`; `Welcome.read_only_tools_report: bool = True`. `RunnerConn.answers_blocked: set[uuid.UUID]`; `set_availability(agent_id, available, problems, read_only_tools: bool | None = None) -> bool` also adds/discards in `answers_blocked` (`read_only_tools is False`) and returns True when that changed too; `retain_agents` filters it. `RunnerRegistry.answers_blocked(agent_id) -> bool` over live connections. `_apply_reports` passes `getattr(r, "read_only_tools", None)`. `candidates` skips `registry.answers_blocked(a.id)`; `agent_state` returns `"offline"` for it. Agents list dict and `AgentOut` gain `answers_blocked: bool = False`.
4. Run the command again: pass.
5. Commit `feat(questions): an agent whose runner says it can't answer is skipped for questions until it can (MC-367)`.

## Step 8 (full detail)

Files: `backend/app/a2a/routing.py`, `backend/app/agent_runs/service.py`, `backend/tests/a2a/test_routing.py`, `backend/tests/a2a/test_run_reasons.py` (new).

1. Tests first:
   - `test_routing.py` `test_run_ending_classifies_how_an_answering_run_ended`: change `("failed", "worktree_failed", …, "failed")` to `"system"` and add `git_state_unreadable`, `files_failed`, `adapter_start_failed` → `"system"`, `("failed", "model_error", …, "failed")`.
   - `test_run_reasons.py` (helpers `_world`, `_agent`, `_question`, `_runs`, `_cleanup` from `tests.a2a.test_routing`, `_conn`, `_set_running` from `tests.a2a.test_review_fixes`): `test_completed_answering_run_keeps_tool_denied` (`finish_run(..., "completed", "", "tool_denied:eval")` → `run.reason == "tool_denied:eval"`); `test_completed_answering_run_drops_other_errors` (`"tool_denied:rm"` → None); `test_model_error_is_kept` (failed `model_error` → reason `model_error`); `test_completed_task_run_ignores_tool_denied` (a workflow run, as in `tests/agent_runs`, completed with `tool_denied:eval` → reason None).
2. Run `cd backend && megoocolab-runner services run test -- uv run pytest tests/a2a/test_routing.py tests/a2a/test_run_reasons.py -q`: fails.
3. Implement: in `routing.py` `PRE_START_FAILURES = frozenset({"git_state_unreadable", "files_failed", "adapter_start_failed", "worktree_failed"})` and `SYSTEM_FAILURES = frozenset({"runner_disconnected", "busy", "shutting_down"}) | PRE_START_FAILURES`, with a comment that this reverses MC-322 for refusals before the agent starts. In `agent_runs/service.py`: add `"model_error"` to `RUNNER_FAILURE_CODES`; `TOOL_DENIED_REASONS = frozenset({"tool_denied:eval", "tool_denied:mcp-megoocolab"})`; in `finish_run` `elif outcome == "completed" and run.question_id is not None and error in TOOL_DENIED_REASONS: reason = error`.
4. Run again, plus `tests/a2a tests/agent_runs -q -n auto`: pass.
5. Commit `fix(questions): a run refused before its agent starts no longer counts against the agent, and the reason of an empty run is kept (MC-367)`.

## Step 9 (full detail)

Files: `backend/app/a2a/routing.py`, `backend/app/a2a/service.py`, `backend/app/a2a/models.py` (comment), `backend/tests/a2a/test_routing.py`.

1. Tests first in `test_routing.py`:
   - `test_system_retry_is_an_entry_not_a_try`: a run failed with `git_state_unreadable` → `q.tries == [{"agent_id": a, "outcome": "system", "reason": "git_state_unreadable", "detail": None, "counted": False}]`, `tried_agent_ids == []`, `attempts == 0`, `system_retries == 1`.
   - `test_try_entry_keeps_its_reason`: a completed run with reason `tool_denied:eval` → entry `{outcome: "no_answer", reason: "tool_denied:eval", detail: "eval", counted: True}`, agent in `tried_agent_ids`, `attempts == 1`; a failed `model_error` run of an agent with `model="opus"` → `detail == "opus"` (None without a model).
   - `test_old_entries_read_as_tries`: `counted_tries` of `[{agent_id, outcome: "failed"}]` returns it.
   - `test_picker_ignores_system_entries`: `question_agents` shows `tried: None` for an agent with only a system entry.
2. Run `cd backend && megoocolab-runner services run test -- uv run pytest tests/a2a/test_routing.py -q`: fails.
3. Implement `record_entry(q, agent_id, outcome, *, reason=None, detail=None, counted=True)` (appends the entry), `record_try(q, agent_id, outcome, reason=None, detail=None)` (tried_agent_ids + `record_entry`), `counted_tries(q)`, `_entry_detail(run, agent)` (`tool_denied:<p>` → `p`; `model_error` → `agent.model`; else None). In `on_answer_run_finished`: the system branch first `record_entry(q, run.agent_id, "system", reason=run.reason, counted=False)`; the try branch `record_try(q, run.agent_id, ending, run.reason, detail)`. `question_agents` and the current `human_reason` join use `counted_tries(q)`. Update the `tries` comment in `models.py`.
4. Run again, then `tests/a2a -q -n auto`: pass.
5. Commit `feat(questions): a question keeps one entry per ended run, tries and system retries apart (MC-367)`.

## Step 10 (full detail)

Files: `backend/app/a2a/schemas.py`, `backend/app/a2a/service.py`, `backend/tests/a2a/test_run_log.py` (new), `backend/tests/a2a/test_resend.py`, `frontend/e2e/questions-resend.spec.ts`.

1. Tests first:
   - `test_run_log.py`: `test_every_sentence` (parametrized over the Sentences table, through `GET /api/questions/{id}` with `tries` set directly); `test_tags` (two system entries then one try: `counted` False/False/True, `retry` 1/2/None); `test_run_log_only_while_open` (empty for `answered` and `withdrawn`; present for `queued`, `routed`, `needs_human`); a removed agent reads `"a removed agent"` with `program` None.
   - `test_resend.py`: `all_tried` text `"Every agent of QBB has tried."` (prefer_only: `"Every agent it was sent to has tried."`), short `"alpha: Failed; beta: Ended without submitting an answer"`; `system_retries_used` text `"The run was dropped or refused 5 times."`, short `"the run was dropped or refused 5 times"`; a removed agent `"a removed agent: Failed"`.
2. Run `cd backend && megoocolab-runner services run test -- uv run pytest tests/a2a/test_run_log.py tests/a2a/test_resend.py -q`: fails.
3. Implement `RunLogEntry` and `QuestionOut.run_log: list[RunLogEntry] = []`; in `service.py` `SYSTEM_SENTENCES`, `entry_sentence(entry)`, `async def run_log(db, q)` (all entries, oldest first, `retry` the running count of non-counted entries, empty unless `q.status in OPEN_STATUSES`), `human_reason` per the contract, `question_out` fills `run_log`. Remove `OUTCOME_WORDS` if nothing else uses it. In `questions-resend.spec.ts` replace the expected text with `Every agent of QRB has tried.` and expect `Ended without submitting an answer.`.
4. Run again, then `tests/a2a -q -n auto`: pass.
5. Commit `feat(questions): a question lists what each run did, and its reasons say it in plain words (MC-367)`.

## Step 11 (full detail)

Files: `frontend/src/lib/api-types.ts` (generated), `frontend/src/lib/questions.ts`, `frontend/src/components/questions/RunLog.tsx` (new), `frontend/src/components/questions/QuestionView.tsx`, `frontend/src/components/questions/__tests__/RunLog.test.tsx` (new).

1. `cd frontend && npm run gen:api`.
2. Tests first in `RunLog.test.tsx` (mockup v1): with a needs_human question whose `run_log` has a try and a system retry, the page shows the heading "What each run did", one row per entry with the agent's name, its program's label, the sentence and the tag "Try" or "Not a try · system retry 1 of 5"; with a queued question and a non-counted entry, the note "Runs refused or dropped before the agent answered are sent again and don't count as a try." under the list; nothing is drawn for an empty `run_log`.
3. Run `npx vitest run src/components/questions`: fails.
4. Implement `export const SYSTEM_RETRY_CAP = 5` in `lib/questions.ts`; `RunLog({ question })` as a `<section aria-label="What each run did">` with an `<h2>` heading, a `<ul>` of rows (`Badge` for the tag, the program label map `AgentsTab.tsx` uses), the note while `queued`/`routed`; render it in `QuestionView` right under the status badge's paragraph, above `human_reason`.
5. Run `npx vitest run src/components/questions`, `npx tsc --noEmit`, `npx eslint src/components/questions src/lib/questions.ts`: pass.
6. Commit `feat(questions): the question page shows what each run did (MC-367)`.

## Step 12 (full detail)

Files: `frontend/src/components/agents/AgentsTab.tsx`, `frontend/src/components/agents/__tests__/AgentsTab.test.tsx`.

1. Tests first: an agent with `problems: ["omp not found"]` shows it; an agent with `answers_blocked: true` and the problem `OMP 19.9.2 can't call MegooColab tools in read-only runs` shows it with the line "Questions are not sent to this agent until OMP's version changes." under it; no list for no problems.
2. Run `cd frontend && npx vitest run src/components/agents/__tests__/AgentsTab.test.tsx`: fails.
3. Implement under the header row: `<ul aria-label="Problems">`, one `<li className="text-xs text-amber">` per problem; under a problem containing "can't call MegooColab tools in read-only runs" while `agent.answers_blocked`, the extra line in `text-muted-foreground`.
4. Run again, `npx tsc --noEmit`, `npx eslint src/components/agents/AgentsTab.tsx`: pass.
5. Commit `feat(agents): My agents shows what is wrong with each agent (MC-367)`.

## Step 13 (full detail)

Files: `frontend/e2e/helpers/runner.ts`, `frontend/e2e/questions-two-agents.spec.ts` (new), `README.md` (the end-to-end tests list).

1. `runner.ts`: `StartRunnerOptions.scenarios?: { omp?: unknown[] }`; when given, `MEGOO_ADAPTER_OMP` becomes `"<fake>" --scenario-var FAKEAGENT_SCENARIO_OMP` and `FAKEAGENT_SCENARIO_OMP` its JSON. `export async function mintRunnerToken(request, name): Promise<{ id: string; secret: string }>` and `linkAgent(request, agentId, tokenId)`; `mintLinkedRunnerToken` uses them.
2. Spec (projects QTA asking, QTB asked; follow `questions-resend.spec.ts` for set-up and clean-up): the admin's Claude Code agent and a new `omp` agent (`POST /api/agents {program: "omp"}`), both `answer_mode: "auto"`, bound to the same QTB clone and linked to one runner token. Claude scenario: `onPrompt(ANSWER_PROMPT, mcp("submit_answer", …))`. OMP scenario: `onPrompt(ANSWER_PROMPT, {exec: {command: "mcp-megoocolab submit_answer --answer_md x"}}, {eval: {code: "await megoocolab.submit_answer({answer_md: 'x'})"}}, say("I could not submit."))`.
   - Test 1, Claude first (`answers_first` on Claude): the question is answered by it.
   - Test 2, OMP first (`answers_first` on OMP only): the question ends `answered` by the Claude agent; while polling it is never `needs_human`; `git branch --list "megoo/QTB-Q2-*"` in the clone lists two branches, one per agent id prefix.
   - Then My agents shows the OMP agent's problem containing "can't call MegooColab tools in read-only runs" and the line "Questions are not sent to this agent until OMP's version changes."
3. Run `cd frontend && megoocolab-runner services run e2e -- npx playwright test e2e/questions-two-agents.spec.ts e2e/questions-resend.spec.ts --reporter=line`: pass. `npx eslint e2e/helpers/runner.ts e2e/questions-two-agents.spec.ts`, `npx tsc --noEmit`.
4. Commit `test(questions): two agents of one clone answer a question end to end (MC-367)`.

## Step 14 (full detail)

Files: `docs/brd.md`, `runner/README.md` (only if it describes how OMP is started; search it for `approval-mode`).

1. In `docs/brd.md`, near A2A-5, describe: each agent answers in its own branch; a run refused before its agent starts (worktree, git state, files, program start) or dropped by the runner is a system retry, at most 5 a round; the question page lists what each run did while it is open; an agent whose OMP can't call MegooColab's tools in read-only runs is skipped for questions until its OMP version changes, and My agents says so.
2. In `runner/README.md`, if applicable: OMP is started with the runner's overlay `<cache>/omp/overlay.yml`, needs OMP 19.8.9 or newer.
3. No test; check the Markdown renders (headings, lists).
4. Commit `docs: how questions route between two agents of one machine and what the question page shows (MC-367)`.

## Final verification

- Runner: `cd runner && go vet ./... && go test ./...`; live, with OMP 19.8.9 installed: `go test -tags omp_live -run TestLiveOmp -v ./internal/jobs/`.
- Backend: `cd backend && megoocolab-runner services run test -- uv run pytest -q -n auto` (includes `tests/a2a`, `tests/workflow`, `tests/mcp`, `tests/runner`, `tests/agents`, `tests/agent_runs`).
- Web app: `cd frontend && npx tsc --noEmit && npm test && npx eslint <changed files>`.
- Browser: `cd frontend && megoocolab-runner services run e2e -- npx playwright test e2e/questions-two-agents.spec.ts e2e/questions-resend.spec.ts e2e/omp.spec.ts e2e/questions.spec.ts --reporter=line`.
