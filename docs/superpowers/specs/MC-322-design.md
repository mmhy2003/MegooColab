# MC-322 design: "Try again" and "Ask a specific agent" for a question that went to a person

## Goal

A question to another project that went to a person can be sent back to that project's agents with one click, to the same agents as before or to one chosen agent, and the asking task picks up again when the answer arrives. A runner that drops, has no room or is closing no longer counts against the agent, so it no longer pushes the question to a person. The question says why it went to a person.

This design is approved together with mockup v1 ("Re-sending a question: question page and the asking task's notice").

## Terms

- **Try**: an answering run that counts against the question. It finished without an answer, it failed for a reason that is the agent's or its machine's setup, its owner stopped it, it broke the read-only rule, or its draft was rejected. Don't say "attempt" for anything else.
- **System retry**: the question goes back to the queue after an infrastructure failure. It is not a try.
- **Re-send**: a person sends the question back to the agents with "Try again" or "Ask a specific agent". Don't say "retry" alone: it could mean either of the above.
- **Preference**: who a question is for (one agent, one program's agents, or nobody in particular) and whether it waits for them (`prefer_agent_id`, `prefer_program`, `prefer_only`). Don't say "choice" or "target agent".
- **With a person**: the question's status is `needs_human`.

## Decisions

Answers the human gave:

- **Try again keeps the preference.** It repeats the same routing. The picker has "Any agent of <project>" on top, which removes the preference. (Rated best or tied on every axis against "always clear it" and "clear only an assigned one".)
- **"Ask a specific agent" is offered with a person and while the question waits in the queue** (`needs_human` and `queued`). "Try again" is offered only with a person. Its weak point is risk: a member of the target project can re-address a question that still waits for the asker's preferred agent. That can surprise, it can't break anything: the change is recorded with their name and the asker can pick again. ("Only with a person" lost because "Waiting for <agent>" would be a dead end; "plus a Stop waiting button" lost because it needs two clicks and one more state change.)
- **Re-send limit: 3 per question, shared by both buttons.** Every "Try again" and every pick in the picker counts.
- **System retry cap: 5**, then the question goes to a person with a reason that says so.
- **Infrastructure failures** are the three the task names plus the runner's `busy` and `shutting_down`.
- **Who may re-send:** the asker, anyone who may answer for the target project, and anyone who may act on the asking task (the people who may withdraw today).
- **People are told again** when a re-sent question goes to a person again.
- **The reason is kept as a list of tries plus a reason code**, and the API composes the sentence when the question is read. ("Just the sentence" lost: frozen names, no per-agent outcome for the picker. "Derive it from the runs" lost: rejected drafts and read-only violations aren't on runs, and a deleted agent's runs are gone.)
- **Mockup v1 kept as drawn**, including the parts tagged `assumed`: the reason sentences, the "2 of 3 re-sends left" counter, the action row above the "Answer it yourself" card, "Being answered by <agent>" kept instead of "Asking <agent>…", the picker's small texts, and the two actions as text links in the task's notice.

Routine choices I made:

- A run its owner stopped by hand still counts as a try, as today.
- Every re-send starts a new round: `attempts` and `system_retries` go back to 0 and the reason is cleared. "Try again" and "Any agent" clear all tries; picking one agent clears only that agent's try, as the task says.
- After a system retry the question is routed at once to another free agent, but not back to the same agent in the same step. The same agent gets it again from the routing loop's next pass (within 60 seconds). This is the backoff that stops a `busy` runner from using up the 5 system retries in a second.
- The picker's agents come from a new `GET`, loaded when the picker opens, not from a field on `QuestionOut`: lists return up to 100 questions and each would need the registry and run counts.
- Rows in question lists (`QuestionList`, `TaskQuestions`) get only the new status text, no buttons.
- The bell notification from `waits.notify_asker` stays a link to the task. The buttons are on the task's notice (`ProjectWaitBanner`), which is where that link leads.
- No confirmation dialog before a re-send: the acceptance asks for one click, and the limit bounds the cost.
- The limits are constants in code beside `MAX_ATTEMPTS`, not settings.

## Verified facts

- `routing.candidates` only returns agents that are bound, available on a live runner, free, untried and (with `prefer_only`) preferred. `routing._untried_bound` keeps a question queued while a preferred bound agent is untried, whatever its state. So "waits for the chosen agent" already works once the preference is set (`backend/app/a2a/routing.py`; `tests/a2a/test_preference.py::test_waiting_for_them_keeps_it_queued_until_one_is_free`).
- `routing.on_answer_run_finished` counts every run that left the question `routed` as a try, whatever ended it. The two places that move a question to `needs_human` repeat the same four calls (`routing.py` lines 131 to 141 and 325 to 334).
- Run endings that reach it: `failed` with `runner_disconnected` (`agent_runs/service.py::_end_disconnected_run`, `_end_lost_run`), `cancelled` with `agent_unavailable` (`routing.release_stale`), `cancelled` with `runner_unauthorized` or `user_deactivated`, `failed` with a runner code or `agent_error` (`finish_run`), and `cancelled` with `cancelled_by` set when the owner stops it. A system cancel always has `cancelled_by` empty.
- The runner reports `busy` and `shutting_down` (`runner/internal/jobs/manager.go` lines 517, 529, 560). `busy` is in `RUNNER_FAILURE_CODES`; `shutting_down` is not, so today it is stored as `agent_error` (`agent_runs/service.py` lines 79 and 1199).
- A question with no try and no bound agent stays `queued` for ever: `route_question` only falls back when `tried_agent_ids` is not empty.
- `service.may_withdraw` allows the asker, an admin and anyone who may act on the asking task. `access.can_answer_question` allows non-viewer members of the target project and admins.
- `GET /api/questions/targets/{key}/agents` already returns each agent as free, busy or offline (`a2a/router.py::target_agents`, `schemas.TargetAgent`).
- Both notices are sent once per question: `waiting_notified_at` (`service.notify_waiting`, also set by the 15-minute job in `notifications/jobs.py`) and `asker_human_notified_at` (`waits.notify_asker`).
- The asking task waits on every open `wait` question (`waits.open_waits` uses `OPEN_STATUSES`) and resumes through `service.on_answered` and `waits.wake_after_commit`. A re-sent question stays open, so nothing on the task or MCP side changes.
- The task's notice is `ProjectWaitBanner.tsx`, fed by `WorkflowOut.project_waits` (`workflow/router.py::_project_waits`, `workflow/schemas.py::ProjectWaitOut`), used in `WorkflowPanel.tsx` and `ChatProjectWait.tsx`.
- Status wording lives in `frontend/src/lib/questions.ts` (`statusLine`, `waitStatusLine`). Task activity texts for questions live in `ActivityThread.tsx` (`question_asked`, `question_answered`).
- API types are generated with `npm run gen:api` (`frontend/package.json`).
- `e2e/questions.spec.ts` starts its own runner with a fake agent whose scenario is matched on the prompt text.

## Architecture

**Backend, `backend/app/a2a/`**

- `routing.py`
  - `run_ending(run)` classifies an ended answering run as `system`, or as a try with an outcome: `violation`, `failed`, `stopped` or `no_answer`.
    - `system`: `failed` with reason `runner_disconnected`, `busy` or `shutting_down`; or `cancelled` with no `cancelled_by` (stale release, revoked runner, deactivated owner).
    - A read-only violation is checked first and is always a try.
  - `on_answer_run_finished` uses it. A try is recorded as today plus its outcome. A system retry adds 1 to `system_retries`; at 5 the question goes to a person (`system_retries_used`); otherwise it is queued and routed with the run's agent left out for this step.
  - `route_question` gets an optional `skip_agent_id`, and its fallback rule becomes: no candidate, no untried bound agent, and the question has a try, a system retry or a re-send. The reason is `all_tried` when there are tries, else `no_agent`. A fresh question to a project without agents still waits in the queue, as today.
  - `_to_human(db, q, reason)` replaces the two repeated blocks: status, reason code, live update, and the two notices. When the question was re-sent before, it clears both notice stamps first, so both notices go out again.
  - Constants: `RESEND_LIMIT = 3`, `SYSTEM_RETRY_CAP = 5`, beside `MAX_ATTEMPTS`.
- `service.py`
  - `may_resend(db, user, q)`: `may_withdraw` or `can_answer_question`.
  - `retry(db, user, q)` and `assign(db, user, q, agent_id)`: lock the question, check permission, status and limit, change the question, record, route. Both end like `reject` does: the router calls `engine.dispatch_queued`.
  - `reject` records the `rejected` outcome with its try.
  - `human_reason(db, q)` composes the reason sentences from the code and the tries.
  - `question_agents(db, q)`: the target project's agents with state and try, for the picker. The free, busy or offline computation moves out of `router.target_agents` into a helper both use.
- `router.py`: three endpoints (below). The two POSTs call `_acted` like the other actions.
- `agent_runs/service.py`: `shutting_down` joins `RUNNER_FAILURE_CODES`.
- `workflow/router.py::_project_waits` fills the new `ProjectWaitOut` fields.

**Frontend, `frontend/src/`**

- `components/questions/ResendActions.tsx` (new): "Try again", "Ask a specific agent ▾" and the counter, drawn as buttons (question page) or text links (task's notice). The picker is a popover in the pattern of `task/AssigneePicker.tsx`; it loads the agents when opened and shows each with a dot and text, never colour alone.
- `QuestionView.tsx`: the reason line under the status badge, the "who asked whom" line while waiting for an agent, and `ResendActions` above the "Answer it yourself" card.
- `ProjectWaitBanner.tsx`: the short reason in the row's status line and `ResendActions` as links before "Answer it yourself".
- `lib/questions.ts`: `statusLine` and `waitStatusLine` say "Waiting for <agent>" for a queued question that waits for one agent; a `useQuestionAgents` hook; the query key.
- `ActivityThread.tsx`: text for the new `question_resent` event.
- `lib/api-types.ts` regenerated.

## Data and interfaces

**`a2a_questions`, one migration** (all with server defaults, so existing rows are valid):

| Column | Type | Meaning |
|---|---|---|
| `tries` | JSONB list, default `[]` | One `{agent_id, outcome}` per try of the current round. Outcomes: `failed`, `no_answer`, `stopped`, `rejected`, `violation`. Written and cleared together with `tried_agent_ids`, which routing keeps using. |
| `human_reason` | String(30), null | Why it is with a person: `all_tried`, `tries_used`, `system_retries_used`, `no_agent`. Cleared by a re-send. |
| `resends` | int, default 0 | Re-sends used. Never reset. |
| `system_retries` | int, default 0 | System retries in the current round. |
| `resent_by_user_id` | FK users, `SET NULL`, null | Who re-sent it last. |

**Endpoints**

- `POST /api/questions/{id}/retry` returns `QuestionOut`.
  - Only with a person, else 409 `not_needs_human`. Not allowed: 403 `forbidden`. Limit used: 409 `retry_limit`. Not readable: 404, as the other actions.
  - Clears `tried_agent_ids` and `tries`, sets `attempts` and `system_retries` to 0, clears `human_reason`, adds 1 to `resends`, sets `resent_by_user_id`, status `queued`, then routes. The preference is untouched.
- `POST /api/questions/{id}/assign` with `{agent_id: uuid | null}` returns `QuestionOut`.
  - With a person or queued, else 409 `not_assignable`. Same 403 and 409 `retry_limit`.
  - With an agent: it must be one of `service.project_agents(target)` (bound, owner has access), else 422 `agent_not_available`, the code `ask` already uses. Sets `prefer_agent_id`, clears `prefer_program`, sets `prefer_only = true`, removes that agent's try, resets the round counters, then routes.
  - With `null` ("Any agent"): removes the preference and does what `retry` does.
- `GET /api/questions/{id}/agents` returns a list of `QuestionAgent`: `id`, `name`, `program`, `state` (`free`, `busy`, `offline`), `tried` (an outcome, or null), `waiting_for` (true for the agent the question waits for now). For anyone who can read the question.

**Schemas**

- `QuestionOut` gains `human_reason: {code, text, short} | null`, `can_retry`, `can_assign` (state and permission, not the limit), `resends_left`, `resent_by: Ref | null`.
- `ProjectWaitOut` gains `reason: str | null` (the short text), `waiting_for: str | null` (agent name), `can_retry`, `can_assign`, `resends_left`.

**Reason texts**

| Code | `text` (question page) | `short` (task's notice) |
|---|---|---|
| `all_tried` | "Every agent of SLW has tried: slw-claude failed, slw-codex gave no answer." With a waiting preference: "Every agent it was sent to has tried: …" | "slw-claude failed, slw-codex gave no answer" |
| `tries_used` | "3 tries used." | "3 tries used" |
| `system_retries_used` | "The runner kept dropping the run (5 system retries)." | "the runner kept dropping the run" |
| `no_agent` | "No agent of SLW can answer it." | "no agent of SLW can answer it" |

Outcome words: `failed` "failed", `no_answer` "gave no answer", `stopped` "was stopped by its owner", `rejected` "had its draft rejected", `violation` "changed files in a read-only session". A deleted agent reads "a removed agent".

**Events and audit**

- Audit: `a2a.question.retried` and `a2a.question.assigned` (`agent_id`, or null for "Any agent"), both with the actor and the re-send number.
- Task event on the asking task, when there is one: `question_resent` with `question_id`, `target_key`, `number` and `agent_name`. Activity text: "sent Q7 back to SLW's agents" or "asked slw-omp to answer Q7".
- Live updates through the existing `service.notify`.

## Error handling and edge cases

- **Two people re-send at once, or one re-sends while another answers.** Both actions lock the question first (`service.lock_question`) and check the status under the lock. The loser gets 409.
- **The chosen agent is offline or busy.** The question stays queued and reads "Waiting for <agent>". The routing loop and a runner's hello route it when the agent is free, as for an asker's preference today.
- **The chosen agent is unbound, or its owner loses access, while the question waits.** No untried bound agent is left and the question was re-sent, so the loop's next pass moves it to a person with `no_agent`.
- **"Try again" when the project's only agent is gone.** The same: back with a person at once, with `no_agent`.
- **Picking the agent the question already waits for.** The picker shows it as "waiting for it" and disabled, so it doesn't cost a re-send.
- **Limit used.** Both actions show disabled with "No re-sends left. Answer it yourself or withdraw it." The API answers 409 `retry_limit` if called anyway.
- **A re-pick while queued counts as a re-send** even though no run started. This keeps the rule one sentence.
- **A read-only violation on a run that also ended by infrastructure** is a try.
- **The owner stops the run.** A try with outcome `stopped`.
- **The question was answered or withdrawn while its run ended.** `on_answer_run_finished` returns early as today: the status is no longer `routed`.
- **The asker chose "Go on without it" earlier.** A re-send still works; the answer arrives as an ordinary one.
- **Rows from before the migration.** A question already with a person has no reason code: the page shows no reason line and the buttons work. An agent in `tried_agent_ids` without an entry in `tries` shows as "tried" in the picker.
- **Viewers** see the reason and status, no actions.

## Testing

Backend, pytest in `backend/tests/a2a` (new `test_resend.py`, additions to `test_routing.py`):

- Retry from `needs_human`: queued and routed, tries cleared, counters reset, preference kept, audit entry and task event recorded with the actor.
- Retry refused: answered, withdrawn, queued, routed (409); a user without access (404 or 403); the fourth re-send (409 `retry_limit`).
- Assign: routed only to that agent; waits while it is offline, routed when its runner says hello; refused for an agent not bound to the project (422); allowed while queued; refused while routed or draft; `null` removes the preference and clears the tries.
- Retry and assign share the limit.
- People who may act on the asking task may re-send; a viewer may not.
- A `runner_disconnected` run, a stale release, a system cancel, `busy` and `shutting_down` each leave `tried_agent_ids` and `attempts` unchanged and add a system retry; the fifth moves the question to a person with `system_retries_used`.
- After a system retry the question goes to another free agent at once, and not back to the same agent in the same step.
- A real no-answer still counts, `MAX_ATTEMPTS` still applies, an owner's stop counts, a rejected draft records `rejected`.
- The reason code is stored and the composed text names each agent and outcome; `no_agent` after a re-send to a project whose agent is gone.
- A re-sent question that goes to a person again sends both notices again; a first fallback behaves as today.
- `GET /api/questions/{id}/agents`: states, tries, `waiting_for`.
- `shutting_down` is stored as the run's reason.
- `project_waits` carries the new fields.

Frontend, Vitest (`components/questions/__tests__`):

- The actions show only for `needs_human` (both) and `queued` (picker only), and only when `can_retry` or `can_assign`.
- The picker lists "Any agent" and each agent with status text and try outcome; the waiting agent is disabled.
- The actions call the endpoints and refresh the queries; at 0 re-sends left they are disabled with the message.
- The reason line, "Waiting for <agent>", and the banner's links and short reason.
- The activity text for `question_resent`.

Playwright (`e2e/questions.spec.ts` or a new spec with its own project keys): a question whose first answering run gives no answer goes to a person, the reason shows, "Try again" sends it back, the fake agent answers, and the question is answered.

## Risks

- **A runner that keeps answering `busy` uses up the 5 system retries in about five minutes.** The question then says "The runner kept dropping the run" and a person can re-send. A question that often shows this reason on a healthy runner would be the sign that the 60-second spacing is too short.
- **A broken machine setup still counts as a try.** With one bound agent, a single worktree or adapter failure still sends the question to a person. That is intended (another agent should get it, and "Try again" is one click), but it means the first half of the task's complaint is only eased for infrastructure failures.
- **The e2e needs the fake agent to answer differently on the second run of the same prompt.** If its scenario can't do that, the spec restarts the runner with a second scenario between the two runs, which it can since it starts the runner itself.
- **A re-send by a target-project member can change the asker's preference.** It is recorded and reversible; complaints from askers would be the sign to restrict it.

## Deferred

- **Changing the agent while a run is at work or a draft waits** (`routed`, `draft`). Reopen if people ask to pull a question away from a slow agent; today the owner can stop the run.
- **Retrying the same agent automatically after a real failure when it is the only one.** Reopen if single-agent projects still see too many questions with a person after this ships.
- **Limits as organization settings.** Reopen if 3 and 5 turn out wrong for someone.
- **The re-send actions on list rows and in the bell notification.** Reopen if people ask for them there.

## Out of scope

- The MCP tools and the asking agent's side: unchanged.
- How runners reconnect and hold runs (MC-214).
- Questions to people, drafts and their approval, the Knowledge Base filing of answers.
