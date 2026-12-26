# MC-384 plan: bump the runner's ACP adapters and require Node.js 22

## Goal
The runner starts `@agentclientprotocol/claude-agent-acp@0.120.1` and `@agentclientprotocol/codex-acp@2.18.0`, so the Agents page lists the newly released models and their effort levels. `doctor` and the docs ask for Node.js 22+, because the new Claude adapter needs it.

## Architecture
Only the pin strings change in `adapters.forOS`. Model and effort discovery (`jobs/model.go`), modes, MCP servers, steering and resume stay as they are. The changelog review in the design found nothing there that needs a code change. `doctor.checkNode` raises its minimum major version from 20 to 22, and its hint text says so. Real runs with each adapter then confirm the design's assumptions: ACP v1 is still negotiated, the `default` mode is still offered, and `thought_level` still comes back after a model switch.

## File map
| File | Change | Responsibility |
|---|---|---|
| `runner/internal/adapters/adapters.go` | M | Lines 85 and 88: pins `claude-agent-acp@0.120.1` and `codex-acp@2.18.0` |
| `runner/internal/adapters/adapters_test.go` | M | `TestDefaultSpecs` (lines 74 and 78) asserts the new pins |
| `runner/cmd/doctor.go` | M | `nodeHint` (line 23) says "Node.js 22+"; `checkNode` (lines 154–155) refuses major < 22 |
| `runner/cmd/doctor_test.go` | M | Node versions that should pass become v22.x; a v20.x case is refused |
| `runner/README.md` | M | Line 9: "Node.js 22 or newer" |
| `docs/install.md` | M | Line 15: "Node.js 22+" |

A `git grep` for `Node.js 20`, `0.94.0` and `codex-acp@2.3` outside `docs/superpowers` and `docs/releases` finds only these lines. The historical notes stay as they are, as the design says. Release notes are written in the runner release, not in this change.

## Steps

### 1. Pin claude-agent-acp 0.120.1 and codex-acp 2.18.0
Before you start, check whether a newer stable version is out (`npm view @agentclientprotocol/claude-agent-acp dist-tags.latest`, and the same for codex-acp). Ignore `-preview.N` builds. If there is a newer stable version, read its changelog entries against the design's checklist and use that version in both the test and the code. Otherwise use 0.120.1 and 2.18.0.

1. **Test first.** In `runner/internal/adapters/adapters_test.go`, `TestDefaultSpecs`:
   - line 74: change the expected args to `[]string{"-y", "@agentclientprotocol/claude-agent-acp@0.120.1"}`;
   - line 78: change them to `[]string{"-y", "@agentclientprotocol/codex-acp@2.18.0"}`.
2. Run `cd runner && go test ./internal/adapters/ -run TestDefaultSpecs`. Expected: FAIL with `claude spec = {... @agentclientprotocol/claude-agent-acp@0.94.0 ...}`.
3. **Implement.** In `runner/internal/adapters/adapters.go` `forOS`:
   - line 85: `pkg = "@agentclientprotocol/claude-agent-acp@0.120.1"`;
   - line 88: `pkg = "@agentclientprotocol/codex-acp@2.18.0" // replaces the deprecated @zed-industries/codex-acp`.
   - Do not change `claudeEnv`.
4. Run `cd runner && go vet ./internal/adapters/ && go test ./internal/adapters/`. Expected: PASS.
5. Commit: `feat(runner): pin claude-agent-acp 0.120.1 and codex-acp 2.18.0 (MC-384)` (with the Co-Authored-By trailer).

### 2. doctor and the docs require Node.js 22
1. **Test first.** In `runner/cmd/doctor_test.go`:
   - `TestDoctorReportsMissingNode` (line 43): expect `"Install Node.js 22+ from https://nodejs.org"`.
   - `TestDoctorMissingNpx` (line 52): `fakeRun("v22.1.0")`, so the test still fails on npx and not on the version.
   - `TestDoctorNodeVersionTooOld`: keep the v18.19.0 case. After it, add a v20 case:
     ```go
     d.run = fakeRun("v20.19.0")
     if res := d.checkNode(); res.OK || !strings.Contains(res.Hint, "v20.19.0") || !strings.Contains(res.Hint, "need 22 or newer") {
         t.Fatalf("v20 should be refused: %+v", res)
     }
     ```
     Keep the existing v22.3.1 pass case last.
   - `TestDoctorRunExitsNonZeroOnFailure` (line 118): `fakeRun("v22.0.0")`, so `[OK] node: ` still holds.
   - Leave `TestDoctorOmpMissingIsNotAFailure` (line 155) as it is. That value is omp's version output, not Node's.
2. Run `cd runner && go test ./cmd/ -run 'TestDoctor'`. Expected: FAIL in `TestDoctorReportsMissingNode` (hint still says 20+) and in `TestDoctorNodeVersionTooOld` (v20.19.0 accepted).
3. **Implement** in `runner/cmd/doctor.go`:
   - line 23: `const nodeHint = "Install Node.js 22+ from https://nodejs.org — the Claude Code and Codex adapters run on it"`;
   - lines 154–155: `if major < 22 {` … `fmt.Sprintf("found %s, need 22 or newer. %s", ver, nodeHint)`.
4. Docs:
   - `runner/README.md:9` → `- Node.js 22 or newer with \`npx\` on the PATH (the agent adapters are started through it).`
   - `docs/install.md:15` → replace `Node.js 20+` with `Node.js 22+` and keep the rest of the line.
5. Run `cd runner && go vet ./cmd/ && go test ./cmd/`. Expected: PASS. Then run `git grep -n 'Node.js 20' -- runner docs/install.md`. Expected: no output.
6. Commit: `feat(runner): doctor and the docs require Node.js 22, which the new Claude adapter needs (MC-384)`.

## Final verification
1. `cd runner && go vet ./... && go test ./...` passes. Go has no separate parallel form here: `go test ./...` already runs packages in parallel.
2. **Real runs.** These need a registered runner with Node 22 and a MegooColab server. The owner or the finish run does them with the runner built from this branch (`cd runner && go build -o megoocolab-runner .`), or on a current runner with `MEGOO_ADAPTER_CLAUDE_CODE` / `MEGOO_ADAPTER_CODEX` set to the new `npx -y …@version` lines.
   - **Claude Code 0.120.1:**
     - The Agents page model pickers list the new Claude models, each with its effort levels.
     - A per-stage model choice applies.
     - The run log shows `set_mode "default"` succeeding, and `default` is in `availableModes`.
     - A read-only run is asked before it edits.
     - Hub MCP servers and `mcp__megoocolab` tools work.
     - A steer during a turn reaches the agent.
     - A resumed run keeps its model.
   - **Codex 2.18.0:** the same checks for models, efforts, stage model, resume and the megoocolab MCP tool.
   - Record which previously missing model now appears.
3. **What to do if a real run fails:**
   - **The adapter negotiates ACP v2.** Symptoms: `-32602` on stdio servers, or `initialize` changes shape. Add `"CLAUDE_AGENT_ACP_PROTOCOL=v1"` to `claudeEnv` in `adapters.go`, with a test in `adapters_test.go` that the claude spec's `Env` contains it. Commit as `fix(runner): …(MC-384)`.
   - **`default` mode is missing, or effort levels come back empty.** Stop and reopen that point as a decision, as the design says.
4. Release in the next runner release (minor bump). The notes say "Node.js 22+ is now required" and name the new pins. Pushing and releasing wait for the owner's word.
