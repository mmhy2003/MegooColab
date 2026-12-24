# MC-367: questions to other projects are answered again when a machine has an OMP agent and a second agent

This design goes with mockup **v1** ("Question page: what each run did"), accepted without change.

## Goal

A question to a project whose machine runs an OMP agent and a Claude Code agent is answered by an agent: OMP can call MegooColab's tools in read-only runs again, and a second agent gets its own worktree branch instead of being refused. A question that still fails shows what each run did, and a refusal before the agent starts no longer counts against the agent.

## Terms

- **Answering run**: the read-only run in which an agent answers a question to its project (role `answer`, worktree `<agent>/<KEY>-Q<n>`).
- **Read-only check**: the runner compares the worktree's git state before and after a read-only run, and refuses to start a run it could not check. Avoid "R1" in user-facing text.
- **Try**: an answering run that counts against its agent; the agent is not asked again in this round (MC-322).
- **System retry**: the question goes back to the queue without a try. Another free agent gets it at once, the same agent again within 60 seconds, at most 5 in a round (MC-322).
- **Pre-start refusal**: the runner refuses a run before the agent gets its prompt.
- **Direct tools**: OMP gives the model each MegooColab tool as its own tool (`mcp__megoocolab_submit_answer`). Avoid "top-level tools".
- **Tool commands**: OMP's default since 19.4: the model reaches MegooColab through the `mcp-megoocolab` command in bash or the `megoocolab` global in `eval`.
- **Overlay**: a config file the runner owns and passes to OMP with `omp acp --config <file>`.
- **Run log**: the list "What each run did" on the question page.

## Decisions

### Locked decisions

**OMP gets direct tools in every run, through the runner's overlay. The read-only policy is not changed.**

| Option | UX | Correctness | Risk | Cost |
|---|---|---|---|---|
| **Direct tools in every run** | good | good | mixed | mixed |
| Direct tools in read-only runs only | mixed | mixed | mixed | good |
| Allow the `mcp-megoocolab` command in the policy | mixed | mixed | mixed | good |
| Allow the command and `eval` in the policy | good | poor | poor | good |

- Weakest axis of the chosen option: risk, meaning "could break". The settings are read from OMP's docs and were not run in the design stage, and a later OMP may change them. Cost is also mixed: every model request carries all tool schemas again, as before OMP 19.4.
- Read-only runs only: lost because two ways of starting OMP must be tested and kept.
- The command in the policy: lost because the policy would parse shell quoting to decide what is safe, and long markdown answers stay hard to pass on a command line (three failed attempts in SW-Q54).
- The command and `eval`: lost because the policy would have to parse Python and JavaScript, and a mistake lets code run in a read-only run.

### Routine choices

- Each answering worktree gets its own branch, `megoo/<KEY>-Q<n>-<agent id, first 8 characters>-<slug>` (the human's choice; it was best or tied on every axis). The read-only check is unchanged.
- The runner learns from a run that an OMP agent can't call MegooColab's tools in read-only runs (the human's choice), not from a list of versions.
- System retries are now also `git_state_unreadable`, `files_failed`, `adapter_start_failed` and `worktree_failed` (the human's choice). This reverses MC-322's "a broken machine setup still counts as a try" for these four.
- The run log shows as soon as a run has failed and while the question is open (the human's choice). It is not shown on an answered or withdrawn question.
- My agents shows every problem of an agent, which it does not do today (the human's choice with the mockup).
- The overlay is used for every OMP start: runs, the capability probe and the enforcement spike.
- `OmpMinVersion` moves to the oldest OMP version the build checks with the overlay, 19.8.9 unless an older one is checked. Older versions show "OMP 19.8.9 or newer is needed".
- For questions, an agent that can't answer is treated like an offline agent: routing skips it, a question that waits for it keeps waiting, and the re-send picker shows it as offline.
- `model_error` is reported for answering runs only.
- The learned mark is kept in memory. It is cleared when the runner restarts or `omp --version` changes.

## Verified facts

- A second agent's worktree for the same branch is created with `--detach` (`runner/internal/worktree/worktree.go`, `EnsureFrom`), and a read-only run that does not start on a `megoo/<KEY>-*` branch is refused with `git_state_unreadable` (`runner/internal/jobs/manager.go`, `drive`).
- `pr_review` runs use the `workspace` policy (`backend/app/workflow/engine.py`, `ROLE_POLICY`), so the reviewer's detached worktree never meets that check.
- Answering runs carry role `answer`, a task key `<KEY>-Q<n>` and no `branch` (`backend/app/a2a/routing.py`, `start_fields`), so a new answering branch starts at the clone's HEAD (`runner/internal/startbranch/startbranch.go`, `Resolve`).
- Removing a worktree deletes its `megoo/<KEY>-*` branches and keeps one that another worktree has checked out (`runner/internal/worktree/remove.go`).
- The read-only check decides stash ownership by branch name (`runner/internal/gitstate/gitstate.go`, `ownStash`).
- OMP is started as `omp acp --approval-mode write`, with a note checked against 18.15.0 (`runner/internal/adapters/adapters.go`).
- OMP 19.8.9, session SW-Q55: the tool list has no `mcp__*` tool; MegooColab (54 tools) is one `mcp-megoocolab` command and one `eval` global. The runner denied `eval` and the bash commands. OMP 19.2.1, session SW-Q37: `mcp__megoocolab_submit_answer` was called directly, with no approval request (`~/.omp/agent/sessions/…`).
- OMP's docs: `tools.commands: false` "exposes every enabled tool top-level"; `mcp.namespaceThreshold: 0` turns the namespace off; `--config` overlays apply to `omp acp` sessions and override project and global config; MCP tools are in the "write" tier, which approval mode `write` approves by itself (`docs/settings.md`, `docs/mcp-config.md`, `docs/approval-mode.md`).
- SW-Q38's model error (HTTP 402) is in OMP's session file but in no runner log, so OMP did not pass it on as text.
- The server does not store an answering run's progress (`backend/app/agent_runs/service.py`, `_store_update`), and messages from the runner refuse unknown fields (`backend/app/runner/protocol.py`, `_FromRunner`).
- MC-322 and MC-335 are merged: `SYSTEM_FAILURES`, `SYSTEM_RETRY_CAP = 5`, `tries` and `answers_first` exist (`backend/app/a2a/routing.py`, `backend/app/a2a/models.py`).
- No frontend component reads an agent's `problems`, though the API returns them (`backend/app/agents/service.py`, `agent_problems`).
- The browser tests start a real runner with the fake agent for both programs and one scenario (`frontend/e2e/helpers/runner.ts`).

## Architecture

**1. Worktrees (runner).** `worktree.EnsureFrom` takes the branch's name parts from its caller. For role `answer`, `jobs.Manager.drive` adds the agent id's first 8 characters, made branch-safe with `worktree.Slug`. The prefix the read-only check accepts stays `megoo/<KEY>-`, so a worktree made before this change, on the old branch name, is still reused. The `--detach` path stays for task branches.

**2. OMP start (runner).** `adapters` writes the overlay to `<cache>/omp/overlay.yml` and adds `--config <absolute path>` to OMP's arguments. This happens in one place, so runs, `ProbeCapabilities` and the spike start OMP the same way. With `MEGOO_ADAPTER_OMP` set, nothing is added. The note in `adapters.go` is rewritten for the checked version.

**The build's first step** is a check with real OMP 19.8.9, started by the runner with the overlay: the model has `mcp__megoocolab_*` tools, a read-only run calls `submit_answer` with no permission request, and what a failing model call looks like over ACP is recorded. If the overlay does not give direct tools, the build stops and the human is asked again.

**3. Why a run gave no answer (runner).**
- `acpclient.Client` gets a callback for a denied call of MegooColab's tools by an indirect path: an execute request whose command starts with `mcp-megoocolab`, or one with no command whose `code` names `megoocolab.`. Only the path's name leaves the client (`mcp-megoocolab` or `eval`), never the command or the code.
- A read-only run that completes after such a denial is reported as `completed` with `error: "tool_denied:<path>"`.
- An answering run whose turn ends with no message text, no tool call and no plan is reported as `failed` with `model_error`.
- The same callback, for an OMP agent, marks the current OMP version. `probe()` then adds the problem "OMP <version> can't call MegooColab tools in read-only runs" to every OMP agent and sends `agent_status`. The agent stays available.

**4. Routing and the run log (backend).**
- `run_ending` returns `system` for the four pre-start refusals too.
- `on_answer_run_finished` appends every ended run to `Question.tries`, with its reason, and marks system retries as not counted. `tried_agent_ids` and `attempts` change only for tries.
- `apply_finished` keeps `tool_denied:<path>` as the reason of a completed answering run, and knows `model_error`.
- `candidates` and `agent_state` skip an agent whose runner reported that it can't answer.
- `a2a/service.py` builds the run log's sentences and the reasons from the entries.

**5. Web app.** `QuestionView` draws the run log under the status badge. `AgentsTab` draws each agent's problems, and under the read-only problem the line "Questions are not sent to this agent until OMP's version changes." `docs/brd.md` describes the new routing rules.

## Data and interfaces

**Runner protocol**
- `welcome.read_only_tools_report: true`, sent by a server that takes the new field. An older runner ignores it.
- `agent_status.read_only_tools: false`, sent only to a server that asked, for an agent that can't call MegooColab's tools in read-only runs. Left out otherwise.
- `run_finished.error` may come with outcome `completed`: `tool_denied:eval` or `tool_denied:mcp-megoocolab`. New failure code: `model_error`. An older server ignores the first and stores the second as `agent_error`.

**Question** (`a2a_questions.tries`, JSON, no migration): each entry is `{agent_id, outcome, reason, detail, counted}`. `outcome` gains `system`. An entry without `counted` reads as a try.

**API**
- `QuestionOut.run_log`: a list of `{agent, program, text, counted, retry}`, oldest first, for the current round; empty unless the question is open. `retry` is the system retry's number.
- The agent's API output gains `answers_blocked`.
- `human_reason.text` for `all_tried` becomes "Every agent of <KEY> has tried."; `short` joins the entries' sentences. For `system_retries_used`: "The run was dropped or refused 5 times."

**Run log sentences**

| Entry | Sentence |
|---|---|
| no answer, `tool_denied` | Couldn't call MegooColab's tools (eval denied). |
| no answer, otherwise | Ended without submitting an answer. |
| failed, `model_error` | Its model returned nothing (<the agent's model, or "its program's default model">). |
| failed, another code | Failed (<code>). |
| system, `git_state_unreadable` | Refused before starting: the worktree's git state could not be checked. |
| system, `worktree_failed` | Refused before starting: the worktree could not be prepared. |
| system, `files_failed` | Refused before starting: the run's files could not be written. |
| system, `adapter_start_failed` | Refused before starting: the agent's program could not be started. |
| system, otherwise | The runner dropped the run. |
| stopped, rejected, violation | As today. |

Tags: "Try", or "Not a try · system retry n of 5".

**Overlay file**: `tools.commands: false` and `mcp.namespaceThreshold: 0`.

## Error handling and edge cases

- **Old server, new runner**: no welcome flag, so no new field is sent; the new codes are ignored or stored as `agent_error`.
- **New server, old runner**: no reasons arrive, so entries use today's words. The old runner's `git_state_unreadable` is already a system retry.
- **A permanent pre-start fault with one bound agent**: five system retries, about five minutes, then a person, with the run log saying why.
- **Two agents whose ids share 8 characters**: the second worktree is detached and refused as today, now as a system retry.
- **The overlay can't be written**: `adapter_start_failed`.
- **The person's own OMP config, or a `.omp` folder in the repository**: the overlay wins; `--approval-mode write` still wins over the overlay.
- **A denied indirect call, then an answer by another path**: the question is answered and the run's reason is not used.
- **Re-send**: `tries` is emptied as today, and the run log with it.

## Testing

- **Runner (`go test ./...`)**
  - Two agents of one clone answer the same question one after the other: each starts on its own branch and neither is refused.
  - The reviewer's second worktree of a task branch is still detached, and a workspace run in it works.
  - An answering worktree on the old branch name is reused.
  - OMP's arguments and the overlay's content; none with `MEGOO_ADAPTER_OMP`.
  - A denied `mcp-megoocolab` command and a denied `eval` of `megoocolab` give `tool_denied:<path>`; another denied command does not.
  - An empty answering turn gives `model_error`; an empty turn of another role does not.
  - The OMP problem and `read_only_tools: false` are sent only after a welcome that asked, and are cleared when the version changes.
- **Backend (`tests/a2a`, `tests/runner`, `tests/agent_runs`, `tests/agents`; `tests/workflow` and `tests/mcp` unchanged and passing)**
  - `run_ending` for the four pre-start refusals.
  - Entries, counts and `tried_agent_ids` after tries and system retries; old entries still read.
  - Every sentence of the table, the tags and both reasons.
  - Routing skips an agent that can't answer, and takes it again after a new `agent_status`.
  - A completed answering run keeps `tool_denied:eval`; a completed task run does not.
- **Web app (vitest)**: the run log in both states of the mockup; problems on My agents.
- **End to end (Playwright, `frontend/e2e`)**: two agents on one clone, bound to one project. The fake agent takes its scenario per program. The OMP-like one can only ask for `mcp-megoocolab` and `eval`; the Claude-like one calls `submit_answer`.
  - The OMP-like agent goes first and fails; the second agent runs on its own branch and answers; the question never reaches a person.
  - The Claude-like agent goes first and answers.
  - My agents shows the OMP agent's problem.

## Risks

- **The overlay does not give direct tools on real OMP.** The build's first step shows it; the build stops there.
- **A later OMP changes these settings.** The first read-only OMP run then fails, the agent shows the problem, and questions go to other agents.
- **A false mark.** A model that asks for `mcp-megoocolab` or an `eval` of `megoocolab` although it has direct tools marks its OMP version wrongly. The sign is the problem on an agent whose session files list `mcp__megoocolab_*` tools. Restarting the runner clears it.
- **OMP reports a model error in a way the empty-turn rule misses.** The run log then says "Ended without submitting an answer." The build's first step records what OMP sends, and the rule follows it.
- **More tokens on each OMP request.** A rise in OMP usage after the release is expected.

## Deferred

- **The same reasons for task runs** (brainstorm, plan, review). Reopen when an OMP task stage fails without a visible cause.
- **Keeping the learned mark across runner restarts.** Reopen if the one failed run after each restart is noticed.
- **Allowing the `mcp-megoocolab` command in the read-only policy.** Reopen only if the build's check fails.

## Open threads

- A task that moves to a second agent of the same clone before a read-only stage likely meets the same detached refusal. It was not checked and is not changed here.
- A direct MegooColab tool that OMP asks about, because the person set `tools.approval` to `prompt` for it, is denied by the read-only policy and reported as "Ended without submitting an answer."

## Out of scope

- Changes to the read-only policy's command rules.
- The re-send buttons and the picker's layout.
- MC-335's "Answers questions first".
- The OMP agent's own model configuration.
