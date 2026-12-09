# MC-335 plan: "Answers questions first", a tick per agent

**Goal:** an agent's owner ticks "Answers questions first" in the Agents tab, and questions from other projects then go to a ticked candidate before an unticked one. With no agent ticked, routing stays exactly as it is today.

**Architecture:** a boolean column `agents.answers_first` (default `false`), set through the existing `PATCH /api/agents/{id}` and returned in every `AgentOut`. In `candidates()` (`backend/app/a2a/routing.py`) the sort key gains one element after the asker's preference. No new query is needed, because the agents are already loaded there. In the frontend, a new `AnswersFirstField` becomes the fourth field of the agent card's Settings grid, and a cyan "Answers questions" badge shows on each ticked agent's row in the list.

## Conventions for every step

- Branch `megoo/MC-335-runner-setting-default-agent-for-answeri` (already checked out). One commit per step. The subject is `type(area): what changed (MC-335)`, the body says why, and it ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- TDD: write the test, run it and watch it fail, implement, then run it again and watch it pass.
- Run backend commands from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths> -q`. Never run two pytest commands at once.
- Run frontend commands from `frontend/` (run `npm ci` first if `node_modules` is missing): `npx vitest run <files>`, `npx tsc --noEmit`, `npx eslint <changed files>`. Don't reformat files you don't otherwise change.
- Words: **answers first** (the agent's setting), **ticked agent**, **asker's preference** (`prefer_agent_id`, `prefer_program`, `prefer_only`). Don't say "default agent" or "answer agent".

## File map

| File | Change |
|---|---|
| `backend/app/agents/models.py` | `Agent.answers_first: Mapped[bool]`, default and server default `false` |
| `backend/migrations/versions/<rev>_agent_answers_first.py` (new, generated) | adds `agents.answers_first BOOLEAN NOT NULL DEFAULT false`; downgrade drops it. `down_revision = '6f2d771e8c0b'` |
| `backend/tests/agents/test_answers_first_migration.py` (new) | the migration follows `6f2d771e8c0b`; the column is not nullable and defaults to false |
| `backend/app/agents/schemas.py` | `AgentPatch.answers_first: bool \| None = None`, `AgentOut.answers_first: bool = False` |
| `backend/app/agents/router.py` | `update_agent` sets `agent.answers_first` when it is sent |
| `backend/app/agents/service.py` | `_base_fields` adds `"answers_first": a.answers_first` |
| `backend/tests/agents/test_answers_first.py` (new) | API tests |
| `frontend/openapi.json`, `frontend/src/lib/api-types.ts` | regenerated (`npm run gen:api`) |
| `backend/app/a2a/routing.py` | `candidates()` sort key and docstring |
| `backend/tests/a2a/test_answers_first.py` (new) | routing tests |
| `frontend/src/components/agents/AnswersFirstField.tsx` (new) | the field: label, checkbox, help line, "Saved" |
| `frontend/src/components/agents/__tests__/AnswersFirstField.test.tsx` (new) | field tests |
| `frontend/src/components/ui/Badge.tsx` | optional `title` prop (the tooltip) |
| `frontend/src/components/agents/AgentsTab.tsx` | `save` returns whether the save worked, the fourth Settings field, the badge in the list row |
| `frontend/src/components/agents/__tests__/AgentsTab.test.tsx` | the tick sends the PATCH; the badge shows on ticked rows only |
| `docs/brd.md` | one sentence in A2A-2 |

Nothing changes in the runner (Go), the tokens API, the Tool Hub's machines API, the Runner tab or the "Add agent" dialog (`AgentIn` gets no new field).

## Steps

### 1. Add the `agents.answers_first` column and its migration

**Test first:** create `backend/tests/agents/test_answers_first_migration.py`, copying the shape of `backend/tests/a2a/test_resend_migration.py`:

```python
"""The migration that adds an agent's "answers questions first" (MC-335)."""

import importlib.util
from pathlib import Path

from sqlalchemy import text

from app.core.db import SessionLocal


def _load_migration():
    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_agent_answers_first.py")
    spec = importlib.util.spec_from_file_location("agent_answers_first", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_question_resend_migration():
    assert _load_migration().down_revision == "6f2d771e8c0b"


async def test_answers_first_is_not_nullable_and_defaults_to_false(db):
    async with SessionLocal() as s:
        row = (await s.execute(text(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'agents' AND column_name = 'answers_first'"
        ))).one()
    assert row.is_nullable == "NO"
    assert row.column_default == "false"
```

Run `megoocolab-runner services run test -- uv run pytest tests/agents/test_answers_first_migration.py -q`. It fails: there is no migration file yet (ValueError on unpacking `[path]`), and no column.

**Implement:** in `backend/app/agents/models.py`, after `max_concurrent_runs`, add:

```python
    # questions from other projects go to an agent with this on before one without it (a preference, not a lock)
    answers_first: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
```

(`text` is already imported.) Then generate the migration from `backend/`:
`megoocolab-runner services run migrate -- bash scripts/makemigration.sh "agent answers first"`.
Check the generated `migrations/versions/<rev>_agent_answers_first.py`. `upgrade` should be `op.add_column('agents', sa.Column('answers_first', sa.Boolean(), server_default=sa.text('false'), nullable=False))`, `downgrade` should be `op.drop_column('agents', 'answers_first')`, and `down_revision` should be `'6f2d771e8c0b'`. Remove anything else autogenerate added.

Run up, down and up, and check there is a single head:
`megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head; uv run alembic downgrade -1; uv run alembic upgrade head; uv run alembic heads"`. It prints exactly one head, the new revision.

**Run again:** `megoocolab-runner services run test -- uv run pytest tests/agents/test_answers_first_migration.py tests/core/test_migrations.py tests/agents/test_agents.py -q`. Everything passes, and the model and database comparison is clean.

**Commit:** `feat(agents): store whether an agent answers questions first (MC-335)`

### 2. Read and change `answers_first` through the agents API, and regenerate the types

**Test first:** create `backend/tests/agents/test_answers_first.py`:

```python
"""An agent's "answers questions first": off by default, changed only by its owner, shown with the agent (MC-335)."""

from tests.factories import login, make_project, make_user


async def _agent(client, **body):
    body.setdefault("program", "claude_code")
    r = await client.post("/api/agents", json=body)
    assert r.status_code == 201, r.text
    return r.json()


async def _mine(client, agent_id):
    return next(a for a in (await client.get("/api/agents/mine")).json() if a["id"] == agent_id)


async def test_a_new_agent_does_not_answer_first(client, db):
    await login(client, await make_user(db))
    a = await _agent(client)
    assert a["answers_first"] is False
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_the_owner_ticks_and_unticks_it(client, db):
    await login(client, await make_user(db))
    a = await _agent(client)
    r = await client.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    assert r.status_code == 200 and r.json()["answers_first"] is True
    assert (await _mine(client, a["id"]))["answers_first"] is True
    # a PATCH without it leaves it as it is
    r = await client.patch(f"/api/agents/{a['id']}", json={"max_concurrent_runs": 2})
    assert r.json()["answers_first"] is True
    r = await client.patch(f"/api/agents/{a['id']}", json={"answers_first": False})
    assert r.json()["answers_first"] is False
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_only_the_owner_changes_it(client, client_factory, db):
    owner, other = await make_user(db), await make_user(db)
    await login(client, owner)
    a = await _agent(client)
    c = client_factory()
    await login(c, other)
    r = await c.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    assert r.status_code == 404 and r.json()["detail"] == "agent_not_found"
    assert (await _mine(client, a["id"]))["answers_first"] is False


async def test_a_projects_agents_carry_it(client, client_factory, db):
    owner, member = await make_user(db), await make_user(db)
    await make_project(client, db, "PAY", owner, member)
    await login(client, owner)
    a = await _agent(client)
    await client.put(f"/api/agents/{a['id']}/bindings", json={"bindings": [{"project_ref": "PAY", "local_path": "/r"}]})
    await client.patch(f"/api/agents/{a['id']}", json={"answers_first": True})
    c = client_factory()
    await login(c, member)
    [seen] = (await c.get("/api/projects/PAY/agents")).json()
    assert seen["answers_first"] is True
```

Run `megoocolab-runner services run test -- uv run pytest tests/agents/test_answers_first.py -q`. It fails with `KeyError: 'answers_first'`.

**Implement:**
- `backend/app/agents/schemas.py`: in `AgentPatch`, add `answers_first: bool | None = None  # only when sent`. In `AgentOut`, after `max_concurrent_runs`, add `answers_first: bool = False  # questions from other projects go to it before agents without it`. Don't change `AgentIn`.
- `backend/app/agents/router.py` `update_agent`, after the `max_concurrent_runs` block:
  ```python
      if body.answers_first is not None:
          agent.answers_first = body.answers_first
  ```
  Add no audit record.
- `backend/app/agents/service.py` `_base_fields`: add `"answers_first": a.answers_first,` after `"max_concurrent_runs"`.

**Run again:** `megoocolab-runner services run test -- uv run pytest tests/agents/test_answers_first.py tests/agents/test_agents.py tests/agents/test_machines.py -q`. Everything passes.

**Regenerate the types:** from `frontend/`, run `npm run gen:api`. Then `git diff --stat` shows `frontend/openapi.json` and `frontend/src/lib/api-types.ts` changed, and `AgentOut` / `AgentPatch` carry `answers_first?: boolean`. Run `npx tsc --noEmit`. It passes.

**Commit:** `feat(agents): read and change answers_first through the agents API (MC-335)`

### 3. Route a question to a ticked agent before an unticked one

**Test first:** create `backend/tests/a2a/test_answers_first.py` (code below, under "Step 3 tests"). Run `megoocolab-runner services run test -- uv run pytest tests/a2a/test_answers_first.py -q`. These fail: `test_a_ticked_agent_answers_even_when_busier` and `test_with_both_matching_the_program_the_ticked_one_answers` (the second question goes to the idle unticked agent). The fallback and preference tests may already pass, and that's fine: they guard the behaviour.

**Implement:** in `backend/app/a2a/routing.py` `candidates()`:
- Change `out` to `list[tuple[bool, bool, int, uuid.UUID, Agent]]`.
- Append `out.append((not preferred(q, a), not a.answers_first, running, a.id, a))`.
- Return `[a for *_, a in sorted(out, key=lambda t: (t[0], t[1], t[2], str(t[3])))]`.
- Docstring: "Bound agents of the target project's members, on a live runner that can run answering sessions, with a free slot, not tried for this question; the asker's choice first (only it, when the question waits for it), then the agents whose owner ticked "Answers questions first", then the least busy."

Don't change the filters, `prefer_only`, `MAX_ATTEMPTS`, `skip_agent_id`, `_claim_slot` or `_untried_bound`.

**Run again:** `megoocolab-runner services run test -- uv run pytest tests/a2a/test_answers_first.py tests/a2a/test_routing.py tests/a2a/test_preference.py tests/a2a/test_resend.py -q -n auto`. Everything passes, including `test_route_prefers_least_busy_agent` (nothing ticked behaves as before).

**Commit:** `feat(a2a): route questions to agents that answer first before the others (MC-335)`

#### Step 3 tests

```python
"""A ticked agent ("Answers questions first") gets a question before an unticked one, while it is a candidate;
the asker's preference still comes first (MC-335)."""

import uuid

from sqlalchemy import select

from app.a2a.models import Question
from app.agents.models import AgentBinding
from tests.a2a.test_preference import _ask, _codex, _no_suggestions
from tests.a2a.test_routing import _agent, _cleanup, _online, _question, _route, _runs, _world
from tests.factories import login


async def _tick(client, user, agent):
    await login(client, user)
    r = await client.patch(f"/api/agents/{agent['id']}", json={"answers_first": True})
    assert r.status_code == 200, r.text


async def _routed_to(db, qid) -> str:
    [run] = await _runs(db, qid)
    return str(run.agent_id)


async def test_a_ticked_agent_answers_even_when_busier(client, db):
    m1, m2, asker = await _world(client, db)
    ticked = await _agent(client, m1, max_runs=3)
    idle = await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, idle)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        # it now runs one, the other none: it still answers first
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
    finally:
        _cleanup(m1, m2)


async def test_with_both_ticked_the_less_busy_answers(client, db):
    m1, m2, asker = await _world(client, db)
    a, b = await _agent(client, m1, max_runs=3), await _agent(client, m2, max_runs=3)
    await _tick(client, m1, a)
    await _tick(client, m2, b)
    await _online(m1, a)
    await _online(m2, b)
    try:
        first = await _routed_to(db, await _question(db, asker))
        second = await _routed_to(db, await _question(db, asker))
        assert {first, second} == {a["id"], b["id"]}
    finally:
        _cleanup(m1, m2)


async def test_an_offline_ticked_agent_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m2, other)
    try:
        assert await _routed_to(db, await _question(db, asker)) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_at_its_limit_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1, max_runs=1), await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, other)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        assert await _routed_to(db, await _question(db, asker)) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_already_tried_lets_another_answer(client, db):
    m1, m2, asker = await _world(client, db)
    ticked, other = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, other)
    try:
        project_id = (await db.execute(select(AgentBinding.project_id))).scalars().first()
        q = Question(target_project_id=project_id, number=101, asked_by_user_id=asker.id, title="t", body="b",
                     tried_agent_ids=[ticked["id"]])
        db.add(q)
        await db.commit()
        run = await _route(q.id)
        assert str(run.agent_id) == other["id"]
    finally:
        _cleanup(m1, m2)


async def test_a_ticked_agent_not_bound_to_the_project_is_not_asked(client, db):
    m1, m2, asker = await _world(client, db)
    unbound = await _agent(client, m1, bind=False)
    bound = await _agent(client, m2)
    await _tick(client, m1, unbound)
    await _online(m1, unbound)
    await _online(m2, bound)
    try:
        assert await _routed_to(db, await _question(db, asker)) == bound["id"]
    finally:
        _cleanup(m1, m2)


async def test_the_askers_chosen_agent_wins_over_the_tick(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    ticked, chosen = await _agent(client, m1), await _agent(client, m2)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, chosen)
    try:
        q = await _ask(client, asker, prefer_agent_id=chosen["id"], if_busy="another")
        assert await _routed_to(db, uuid.UUID(q["id"])) == chosen["id"]
    finally:
        _cleanup(m1, m2)


async def test_the_askers_program_wins_over_the_tick(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    codex = await _codex(client, m1)
    claude = await _agent(client, m2)
    await _tick(client, m1, codex)
    await _online(m1, codex)
    await _online(m2, claude)
    try:
        q = await _ask(client, asker, prefer_program="claude_code", if_busy="another")
        assert await _routed_to(db, uuid.UUID(q["id"])) == claude["id"]
    finally:
        _cleanup(m1, m2)


async def test_with_both_matching_the_program_the_ticked_one_answers(client, db, monkeypatch):
    monkeypatch.setattr("app.a2a.service.suggest", _no_suggestions)
    m1, m2, asker = await _world(client, db)
    ticked = await _agent(client, m1, max_runs=3)
    idle = await _agent(client, m2, max_runs=3)
    await _tick(client, m1, ticked)
    await _online(m1, ticked)
    await _online(m2, idle)
    try:
        assert await _routed_to(db, await _question(db, asker)) == ticked["id"]
        q = await _ask(client, asker, prefer_program="claude_code")
        assert await _routed_to(db, uuid.UUID(q["id"])) == ticked["id"]
    finally:
        _cleanup(m1, m2)
```

Notes: `_question` (in `tests/a2a/test_routing.py`) asks through `service.ask`, which routes at once. `_agent(..., bind=True)` binds to project `QBB`. If `if_busy` isn't accepted by `_ask` in the program form, drop it: `prefer_only` defaults as `test_a_program_is_preferred_over_a_less_busy_agent` shows. If `_question` and `_ask` share question numbers in a way that collides, use `_ask` for both questions in the last test.

### 4. `AnswersFirstField`: the tick, its help line and "Saved"

**Test first:** create `frontend/src/components/agents/__tests__/AnswersFirstField.test.tsx`:

```tsx
import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { AnswersFirstField } from "@/components/agents/AnswersFirstField";

afterEach(cleanup);

describe("AnswersFirstField", () => {
  it("shows the stored value and the help line", () => {
    render(<AnswersFirstField value onSave={vi.fn(async () => true)} />);
    expect(screen.getByRole("checkbox", { name: "Answers questions first" })).toBeChecked();
    expect(screen.getByText("Questions")).toBeInTheDocument();
    expect(
      screen.getByText("Questions from other projects go to this agent first. If it's offline or busy, another agent answers."),
    ).toBeInTheDocument();
  });

  it("saves the new value when ticked and says Saved", async () => {
    const onSave = vi.fn(async () => true);
    render(<AnswersFirstField value={false} onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalledWith(true);
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("saves false when unticked", async () => {
    const onSave = vi.fn(async () => true);
    render(<AnswersFirstField value onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalledWith(false);
  });

  it("doesn't say Saved when the save failed", async () => {
    const onSave = vi.fn(async () => false);
    render(<AnswersFirstField value={false} onSave={onSave} />);
    await userEvent.click(screen.getByRole("checkbox", { name: "Answers questions first" }));
    expect(onSave).toHaveBeenCalled();
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
  });
});
```

Run `npx vitest run src/components/agents/__tests__/AnswersFirstField.test.tsx`. It fails because the module is not found.

**Implement:** create `frontend/src/components/agents/AnswersFirstField.tsx`:

```tsx
"use client";

import { useEffect, useId, useState } from "react";

export const ANSWERS_FIRST_HELP =
  "Questions from other projects go to this agent first. If it's offline or busy, another agent answers.";

/** An agent's "Answers questions first", saved as soon as it is ticked or unticked. onSave resolves to whether
 * the save worked; the tick always shows the stored value. */
export function AnswersFirstField({ value, onSave }: { value: boolean; onSave: (next: boolean) => Promise<boolean> }) {
  const helpId = useId();
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  useEffect(() => {
    if (!saved) return;
    const timer = setTimeout(() => setSaved(false), 1500);
    return () => clearTimeout(timer);
  }, [saved]);
  return (
    <div className="space-y-1">
      <p className="text-xs tracking-wider text-muted-foreground uppercase">Questions</p>
      <div className="flex items-center gap-2">
        <label className="flex items-center gap-2 text-sm">
          <input
            type="checkbox"
            checked={value}
            disabled={saving}
            aria-describedby={helpId}
            onChange={async (e) => {
              const next = e.target.checked;
              setSaved(false);
              setSaving(true);
              const ok = await onSave(next);
              setSaving(false);
              setSaved(ok);
            }}
          />
          Answers questions first
        </label>
        {saved && <span role="status" className="text-xs text-green-ink">Saved</span>}
      </div>
      <p id={helpId} className="text-xs text-muted-foreground">{ANSWERS_FIRST_HELP}</p>
    </div>
  );
}
```

`onSave` returns `Promise<boolean>`, a narrowing of the design's `Promise<unknown>`. It lets the field leave out "Saved" after a failed save, as the design requires.

**Run again:** `npx vitest run src/components/agents/__tests__/AnswersFirstField.test.tsx`, `npx tsc --noEmit`, `npx eslint src/components/agents/AnswersFirstField.tsx src/components/agents/__tests__/AnswersFirstField.test.tsx`. All pass.

**Commit:** `feat(agents): add the Answers questions first field (MC-335)`

### 5. Agents tab: the field in Settings and the badge on ticked rows

**Test first:** add these to `frontend/src/components/agents/__tests__/AgentsTab.test.tsx`, inside `describe("AgentsTab")`. They use the file's `agent`, `AGENTS`, `show`, `sent`, `onChanged` and `fetchMock`:

```tsx
  it("ticking Answers questions first saves it and reloads", async () => {
    search = `agent=${AGENTS[0].id}`;
    show();
    await userEvent.click(await screen.findByRole("checkbox", { name: "Answers questions first" }));
    expect(sent("PATCH")).toEqual({ url: `/api/agents/${AGENTS[0].id}`, body: { answers_first: true } });
    await waitFor(() => expect(onChanged).toHaveBeenCalled());
    expect(await screen.findByText("Saved")).toBeInTheDocument();
  });

  it("the tick shows the stored value and a failed save shows the error, not Saved", async () => {
    fetchMock.mockImplementation(async (_url: string, init?: RequestInit) =>
      init?.method === "PATCH" ? new Response(JSON.stringify({ detail: "agent_not_found" }), { status: 404 }) : new Response("[]"),
    );
    search = "agent=a1";
    show([agent({ answers_first: true })]);
    const box = await screen.findByRole("checkbox", { name: "Answers questions first" });
    expect(box).toBeChecked();
    await userEvent.click(box);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByText("Saved")).not.toBeInTheDocument();
    expect(box).toBeChecked();
  });

  it("badges every ticked agent's row and no other", async () => {
    show([
      agent({ answers_first: true }),
      agent({ id: "a2", name: "Mo's Codex", program: "codex", answers_first: true }),
      agent({ id: "a3", name: "Mo's OMP", program: "omp" }),
    ]);
    const badges = await screen.findAllByText("Answers questions");
    expect(badges).toHaveLength(2);
    const rowOf = (name: string) => screen.getAllByText(name).map((el) => el.closest("li")).find(Boolean)!;
    expect(within(rowOf("Mo's Claude Code")).getByText("Answers questions")).toHaveAttribute(
      "title", "Questions from other projects go to this agent first.",
    );
    expect(within(rowOf("Mo's Codex")).getByText("Answers questions")).toBeInTheDocument();
    expect(within(rowOf("Mo's OMP")).queryByText("Answers questions")).not.toBeInTheDocument();
  });
```

Run `npx vitest run src/components/agents/__tests__/AgentsTab.test.tsx`. The new tests fail: there is no checkbox and no badge.

**Implement:**
- `frontend/src/components/ui/Badge.tsx`: add an optional `title?: string` prop and pass it to the `<span title={title}>`.
- `frontend/src/components/agents/AgentsTab.tsx`:
  - Import `AnswersFirstField` from `@/components/agents/AnswersFirstField`.
  - In `AgentDetails`, replace `patch` with a `save` that says whether it worked, and keep `patch` for the other fields:
    ```tsx
    const save = async (json: Record<string, unknown>) => {
      setError(null);
      try {
        await api(`/api/agents/${agent.id}`, { method: "PATCH", json });
        await onChanged();
        return true;
      } catch (err) {
        setError(errorMessage(err));
        return false;
      }
    };
    const patch = async (json: Record<string, unknown>) => {
      await save(json);
    };
    ```
  - After `<RunsField …/>`, inside the `grid gap-3 md:grid-cols-2` div:
    ```tsx
    <AnswersFirstField value={agent.answers_first ?? false} onSave={(next) => save({ answers_first: next })} />
    ```
  - In the list row `title`, between the name `<span>` and the runs `<span>`:
    ```tsx
    {a.answers_first && (
      <Badge tone="cyan" title="Questions from other projects go to this agent first.">Answers questions</Badge>
    )}
    ```
  - Don't add the badge to the card header.

**Run again:** `npx vitest run src/components/agents/__tests__/AgentsTab.test.tsx src/components/agents/__tests__/AnswersFirstField.test.tsx src/components/agents/__tests__/RunsField.test.tsx`, `npx tsc --noEmit`, `npx eslint src/components/agents/AgentsTab.tsx src/components/ui/Badge.tsx src/components/agents/__tests__/AgentsTab.test.tsx`. All pass.

**Commit:** `feat(agents): tick Answers questions first in the Agents tab and badge ticked agents (MC-335)`

### 6. Docs: say how question routing picks among several agents

In `docs/brd.md`, A2A-2 (line 187), replace "If several qualify, any may take it." with:
"If several qualify, the asker's chosen agent or program comes first, then agents whose owner ticked **Answers questions first** (Settings → My agents → Agents), then the least busy; a ticked agent that is offline, busy or already tried is skipped."

There is no test. Check it with `git diff docs/brd.md`: only that line changes.

**Commit:** `docs(brd): describe Answers questions first in question routing (MC-335)`

## Final verification

From `backend/`:
- `megoocolab-runner services run migrate -- bash -c "uv run alembic upgrade head; uv run alembic downgrade -1; uv run alembic upgrade head; uv run alembic heads"`: one head.
- `megoocolab-runner services run test -- uv run pytest -q -n auto`: the full backend suite.

From `frontend/`:
- `npx vitest run`, `npx tsc --noEmit`, `npx eslint src/components/agents src/components/ui/Badge.tsx`.
- `npm run gen:api` followed by `git diff --exit-code openapi.json src/lib/api-types.ts`: the types are current.

Full gate, from the repository root: `make test` (documented in MC-213: backend and frontend suites).
