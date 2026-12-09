# MC-335 — "Answers questions first": a tick per agent

## Goal

In Settings → My agents → **Agents** tab, an agent's owner can tick **"Answers questions first"** on any of their agents. A question from another project then goes to a ticked agent before an unticked one, instead of simply to the least busy agent. With no agent ticked, routing is exactly as today.

This design is approved together with mockup **v3**.

## Terms

- **Answers first**: an agent's own on/off setting (`answers_first`) that puts it ahead of agents without it when a question is routed. Don't say "default agent" or "answer agent": there can be several.
- **Ticked agent**: an agent whose "Answers first" is on.
- **Machine**: one computer that runs the runner, identified by its runner token. Don't say "runner" or "token" for the computer.
- **Asker's preference**: who the question is for, set by the asker (`prefer_agent_id`, `prefer_program`, `prefer_only`), as in MC-322.
- **Candidate**: an agent that can take a question now: bound to the asked project, on a live runner that can run answering sessions, with a free slot, not yet tried for this question.

## Decisions

### Locked decisions

**The setting is a tick on each agent, and any number of agents may be ticked, on one machine or on several.** It is stored on the agent, not on the machine. The task's title and first text say "per machine" with one chosen agent; Mohamed chose this form on mockup v2.

| Option | UX | Correctness | Risk | Cost |
| --- | --- | --- | --- | --- |
| **A tick per agent, any number per machine** | mixed | good | good | good |
| One ticked agent per machine | good | mixed | good | good |
| The machine's select shown on each agent's card | poor | mixed | good | good |

- Weakest axis of the chosen option: UX. There is no single default. With two ticked agents the less busy one answers, and moving the tick from one agent to another takes two clicks.
- "One ticked agent per machine" lost: ticking one agent would silently untick another, and the machine would keep a link to its agent that the code must clear whenever an agent is unlinked or moved.
- "The machine's select on each card" lost: the same setting would appear on every agent of the machine, and changing it on one card would change the others.

### Routine choices

- **The control is in the Agents tab, not the Runner tab** (Mohamed, on mockup v1). The Runner tab doesn't change.
- **A ticked agent goes ahead of every unticked candidate**, whichever machine or person the other agent belongs to. Among ticked candidates, and among unticked ones, the fewest active runs wins, then the id, as today.
- **The asker's preference still wins**: the order is asker's preference, then ticked, then fewest active runs, then id (task text).
- **It is a preference, not a lock**: a ticked agent that is offline, at its run limit, already tried, or not bound to the asked project is not a candidate, and the others answer as today (task text).
- **The field's place and wording** (mockup v3): a fourth field **"Questions"** in the agent card's Settings grid, after Machine, Model and Runs; an on/off control labelled **"Answers questions first"**; the help line "Questions from other projects go to this agent first. If it's offline or busy, another agent answers."
- **It saves as soon as it's ticked or unticked**, with a short "Saved" note, no Save button (mockup v3; the Machine select saves the same way).
- **The badge "Answers questions"** (cyan) shows on every ticked agent's row in the list, with the tooltip "Questions from other projects go to this agent first." Not in the card's header, where the tick itself is.
- **An agent that isn't linked to a machine has the same working tick.** The tick belongs to the agent and stays when it is linked, unlinked or moved to another machine.
- **Off for every existing and new agent.** "Add agent" gets no new input.
- **Every viewer of an agent sees `answers_first`** in the API, like `answer_mode`. Only the Agents tab draws it.
- **No audit record** for the change, as for the answer mode and the run limit today.
- **Docs:** no help page covers question routing (`docs/` holds `brd.md`, `install.md`, `releasing.md` and release notes). One sentence is added to A2A-2 in `docs/brd.md`, which says "If several qualify, any may take it."

## Verified facts

- `candidates()` in `backend/app/a2a/routing.py` loads the agents bound to the asked project, filters out tried, unavailable, incapable and full ones, and sorts by `(not preferred, active runs, id)`. `route_question` gives the question to the first candidate that still has a free slot (`_claim_slot`). It is the only place that orders agents for a question.
- `Agent` (`backend/app/agents/models.py`) already holds per-agent answering settings: `answer_mode` and `max_concurrent_runs`.
- `PATCH /api/agents/{agent_id}` (`backend/app/agents/router.py`) changes an agent's settings, lets only the owner do it (`get_owned_agent` gives 404 to anyone else), accepts cookie sessions only (`AuthedUser`, `backend/app/auth/deps.py`), and publishes `agents.updated`.
- `agents.updated` makes the browser reload the agents list (`frontend/src/lib/realtime.ts`).
- The Agents tab (`frontend/src/components/agents/AgentsTab.tsx`) draws a Settings grid of two columns with three fields, each saving through that PATCH, and an agent's row through `ListRow` with a `title` slot.
- The app has no switch component. An on/off setting is a checkbox with a text label (`frontend/src/components/hub/ToolsTab.tsx`). `Badge` has a `cyan` tone (`frontend/src/components/ui/Badge.tsx`).
- Tests run every migration and compare the models with the database (`backend/tests/conftest.py`). Migrations are made with `backend/scripts/makemigration.sh`. A migration test exists to copy: `backend/tests/a2a/test_resend_migration.py`.
- The frontend's API types are generated: `npm run gen:api` (`frontend/package.json`).
- "Default agent for workflow" on the Runner tab, mentioned in the task, doesn't exist in this checkout (0.34.0).

## Architecture

Three small changes, each in the module that already owns the thing.

1. **Agents (backend)**: a boolean column on `agents`, accepted by the existing PATCH and returned with every agent.
2. **Routing (backend)**: one more element in the sort key of `candidates()`. The agents are already loaded there, so no new query.
3. **Agents tab (frontend)**: a new field component in the Settings grid and a badge in the list row.

Nothing changes in the runner (Go), the tokens API, the Tool Hub's machines API, or the Runner tab.

## Data and interfaces

**Model and migration**

- `Agent.answers_first: bool`, not null, default and server default `false` (`backend/app/agents/models.py`).
- One migration, made with `scripts/makemigration.sh`: adds `agents.answers_first BOOLEAN NOT NULL DEFAULT false`; the downgrade drops it. A single head.

**API** (`backend/app/agents/schemas.py`, `router.py`, `service.py`)

- `AgentPatch.answers_first: bool | None = None`. When sent, it sets the value. When left out, nothing changes.
- `AgentOut.answers_first: bool`, filled in `_base_fields`, so `GET /api/agents/mine`, a project's agents and Admin → Agents all carry it.
- Then `npm run gen:api` regenerates `frontend/openapi.json` and `frontend/src/lib/api-types.ts`.

**Routing** (`backend/app/a2a/routing.py`, `candidates()`)

- Sort key becomes `(not preferred(q, a), not a.answers_first, running, str(a.id))`.
- The filters, `prefer_only`, `MAX_ATTEMPTS`, `skip_agent_id` and `_claim_slot` are untouched. The docstring says the new order.

**Frontend**

- New `frontend/src/components/agents/AnswersFirstField.tsx`: props `value: boolean` and `onSave(next: boolean): Promise<unknown>`. It draws the label "Questions", the checkbox "Answers questions first", the help line, and "Saved" for about 1.5 seconds after a save that worked.
- `AgentsTab.tsx`: the field is the fourth in the Settings grid, saving with `patch({ answers_first: next })`. In the list, a ticked agent's row shows `<Badge tone="cyan">Answers questions</Badge>` after the name, before the run count and the status dot, with the tooltip.

## Error handling and edge cases

- **Save fails**: the card's existing error line shows the message (`patch` in `AgentDetails`), no "Saved" note appears, and the tick shows the stored value again, because it is drawn from the agent the server returned.
- **Not the owner**: the PATCH answers 404 `agent_not_found`, as today.
- **A ticked agent that is busier than an unticked one** still gets the question, as long as it has a free slot. That is the point of the tick.
- **A ticked agent at its run limit, offline, already tried, or not bound to the asked project** isn't a candidate; the next in the order answers. Nothing waits for it.
- **Every candidate ticked** orders exactly like none ticked.
- **Asker's preference**: with `prefer_agent_id` or `prefer_program`, the preferred agents come first whatever their ticks; the tick orders agents inside the preferred group and inside the rest. With `prefer_only`, only preferred agents are candidates, as today.
- **After a system failure** (`skip_agent_id`), a ticked agent is left out of that one pass like any other.
- **"Try again" and "Any agent" (MC-322)** clear the tried list; the ticked agent is first again on the next pass.
- **Manual answer mode**: a ticked agent's answers still wait for its owner's approval. The tick doesn't change the answer mode.
- **Shared project**: a member's ticked agent goes ahead of other members' unticked agents, even idle ones.
- **Unlinked agent**: the tick can be set; it has no effect until the agent is on a live machine.

## Testing

Backend (pytest, run as the project does: `megoocolab-runner services run test -- uv run pytest <paths> -q` from `backend/`):

- `tests/a2a` (routing), with two agents bound to the asked project:
  - the ticked one has more active runs and a free slot → it is routed;
  - both ticked → the less busy one is routed;
  - none ticked → the less busy one is routed (the existing test stays green);
  - the ticked one is offline, at its run limit, already tried, or not bound → the other is routed;
  - `prefer_agent_id` names the unticked one → it is routed;
  - `prefer_program` matches only the unticked one → it is routed; when both match, the ticked one is routed.
- `tests/agents` (API): a new agent has `answers_first == false`; PATCH `true` then `false` is stored and returned by `GET /api/agents/mine`; a PATCH without the field leaves it; another person's PATCH → 404; a project's agents list carries the field.
- Migration: a test like `test_resend_migration.py` checks the column is not nullable with default `false`; the migration is run up, down and up; the model and database comparison in `conftest.py` stays clean.

Frontend (Vitest, `npx vitest run`, plus `npx tsc --noEmit` and eslint on the changed files):

- `AnswersFirstField`: shows the stored value; a click calls `onSave` with the new value; "Saved" appears after a save that worked and not after one that failed.
- `AgentsTab`: the tick sends `PATCH /api/agents/{id}` with `{ answers_first: true }` and reloads; the badge shows on each ticked agent's row and on no other; two ticked agents both show it.

## Risks

- **One agent takes most questions.** A ticked agent with a high run limit answers nearly everything, and with manual answer mode its owner gets more drafts to approve. It would show as that agent's run count staying high while others idle, and as questions sitting in draft.
- **A ticked agent that keeps failing** costs each question one try before another agent gets it. It would show as questions whose first try is always that agent with a "failed" outcome.
- **Other members can't see why an agent is first.** The value is in the API for a project's agents, but only the owner's Agents tab draws the badge. It would show as members asking why an idle agent was passed over.

## Deferred

- **The badge on a project's Agents page and on Admin → Agents.** Reopen when members of a shared project need to see who answers first.
- **A different choice per project.** Reopen if someone wants an agent first for one project and not for another.

## Open threads

- **The task's title and description still describe a Runner-tab select with one agent per machine.** I couldn't change them from this stage (`not_allowed_in_role`). They need a person's edit; this design is what gets built.

## Out of scope

- The Runner tab, the tokens API and the Tool Hub's machines API.
- The "Add agent" dialog.
- The asker's preference, the "Ask a specific agent" picker and the re-send rules (MC-322).
- The runner (Go) and the answer mode.
