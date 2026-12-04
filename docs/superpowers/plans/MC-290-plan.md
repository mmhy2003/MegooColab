# MC-290 implementation plan: freestyle chats can show mockups

## Goal
In a freestyle chat, the agent can call `show_mockup`. The newest shown mockup sits in the chat's thread, in a mockup panel with the version switcher. A question mockup still lets the person preselect an option by clicking, then press Send.

## Architecture
- **Backend.** One role is added to `TOOL_ROLES["show_mockup"]`. `GET /api/tasks/{key}/mockups` gains `from_question`. The default `freestyle` methodology text learns the tool, and its new hash is appended to the history. The stage check and `_design_pending` are not changed; tests pin them.
- **Frontend.** `MockupPanel` gets optional `feedback`, `follow`, `picked` and `onPick` inputs. `ActivityThread` gets an optional `mockupPanel` version. When it is set, that `mockup.shown` row carries the panel and older shown rows get a "View" button. `RoundSections` decides, for a freestyle chat only, whether the panel goes in the thread, falls back to the top section without Feedback, or isn't drawn.
- **E2E.** A new Playwright spec, `frontend/e2e/chat-mockups.spec.ts`, with a fake agent.

## Conventions for every step
- **Branch:** `megoo/MC-290-freestyle-chats-let-the-agent-show-mocku`, already checked out.
- **Commits:** one Conventional Commit per step, `type(area): sentence (MC-290)`. The body says why. The commit ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- **Backend tests** run from `backend/`: `megoocolab-runner services run test -- uv run pytest <paths> -q`. Never run two pytest commands at the same time. Before each backend commit, also run `megoocolab-runner services run test -- uv run pytest tests/workflow tests/mcp -q -n auto`.
- **Backend lint** runs from `backend/`: `uv run ruff check <changed files>`.
- **Frontend checks** run from `frontend/`: `npx vitest run <paths>`, `npx tsc --noEmit` and `npx eslint <changed files>`. Don't run Prettier.

## File map
| File | Change |
| --- | --- |
| `backend/app/mcp_server/workflow_tools.py` | `TOOL_ROLES["show_mockup"]` = `{brainstorm, freestyle}`; the docstring says "task or chat" |
| `backend/tests/workflow/test_mockups.py` | freestyle tests; the role loop skips freestyle |
| `backend/tests/mcp/test_workflow_tools.py` | `ALLOWED["show_mockup"]` |
| `backend/tests/workflow/test_freestyle_setup.py` | `show_mockup` moves to the allowed tools |
| `backend/app/workflow/methodology_texts/defaults/freestyle.md` | Tools list and the `**Mockups.**` paragraph |
| `backend/app/workflow/methodology_history.py` | the new freestyle hash |
| `backend/tests/workflow/test_methodology.py` | a new test for the freestyle text |
| `backend/app/workflow/router.py` | `MockupOut.from_question`, set in `list_mockups` |
| `backend/tests/workflow/test_questions.py` | a `from_question` test |
| `frontend/src/lib/types.ts`, `frontend/src/lib/api-types.ts` | `from_question` (`api-types.ts` is generated) |
| `frontend/src/components/workflow/MockupPanel.tsx` (+ test) | `feedback`, `follow`, `picked`, `onPick` |
| `frontend/src/components/task/ActivityThread.tsx` (+ test) | `mockupPanel` input, the panel row and "View" rows |
| `frontend/src/components/chats/RoundSections.tsx` (+ test) | freestyle placement logic |
| `frontend/e2e/chat-mockups.spec.ts` | new |
| `README.md` | a paragraph in the end-to-end section, after the `mockups.spec.ts` one |

## Code referenced by the steps

### A. Backend: a freestyle run in tests (`test_mockups.py`)
```python
from tests.chats.helpers import start, world
from tests.chats.test_chat_workflow import _round
from tests.workflow.test_freestyle_engine import _end
from tests.workflow.test_engine import _wf  # already imports _events, _finish, _runs, _started

async def _freestyle_run(client, db):
    """A freestyle chat's round and its first run (the same set-up as tests/chats/test_freestyle_tasks.py)."""
    w = await world(client, db)
    chat = await start(client, mode="freestyle")
    rnd = await _round(db, chat)
    [run] = await _runs(rnd.id)
    return w, chat, rnd, run
```
Tests take `client, db, tc_factory`, use `tc = tc_factory(lifespan=True)` and `token = await _run_token(run)`, and call tools with `_tool(tc, token, "show_mockup", key=rnd.key, html=HTML, title=...)`.

### B. Methodology text (`freestyle.md`, Tools section)
Replace the `ask_human` bullet with:
```
- `ask_human(key, question, choices?, mockup_html?, mockup_title?, mockup_choices?, form?)`: ask the person only when you truly cannot proceed without an answer. If a
  reasonable choice exists, make it and say so in your reply.
```
After the `show_card` bullet, add:
```
- `show_mockup(key, html, title)`: show a screen or a flow as a mockup in the chat, then keep working.
```
After the `**Cards.**` paragraph and before "`key` is the task key…", add:
```
**Mockups.** Show a mockup only when the person asks for one ("show me a mockup", "draw how it would look"), or when
a screen or a flow is clearly easier to show than to describe. Never show one unprompted for other kinds of work. A
mockup is one self-contained HTML document (inline CSS and JS only, at most 2 MB) shown in a sandboxed frame: it
cannot call the network or read cookies. Make it follow the project's own look, and keep it as small as shows the
point. Each one becomes the chat's next version (v1, v2, …), at most 50 in a chat. `show_mockup` shows a version and
lets you keep working: say in your reply what it shows and ask what to change, then show the next version. To let
the person choose between options, ask with `ask_human` and `mockup_html`, `mockup_title` and `mockup_choices`: put
`data-megoo-choice="<id>"` on each clickable option and list every such id in `mockup_choices` (at most 12). A click
only preselects; the person still sends the answer. Still reply in text.
```

### C. `list_mockups` (`backend/app/workflow/router.py`)
```python
class MockupOut(BaseModel):
    id: uuid.UUID
    version: int
    title: str
    choices: list[str]
    created_at: datetime
    from_question: bool = False  # sent with an ask_human question (MC-290)

@router.get("/api/tasks/{key}/mockups")
async def list_mockups(key: str, user: AuthedUser, db: DbSession) -> list[MockupOut]:
    task, _ = await get_task_for(db, user, key)
    rows = (await db.execute(select(Mockup).where(Mockup.task_id == task.id).order_by(Mockup.version))).scalars()
    asked = set((await db.execute(
        select(WorkflowQuestion.mockup_id).where(WorkflowQuestion.task_id == task.id, WorkflowQuestion.mockup_id.is_not(None))
    )).scalars())
    return [
        MockupOut(id=m.id, version=m.version, title=m.title, choices=list(m.choices or []), created_at=m.created_at,
                  from_question=m.id in asked)
        for m in rows
    ]
```

### D. `MockupPanel` contract
```ts
export function MockupPanel({ taskKey, disabled = false, feedback = true, follow, picked, onPick }: {
  taskKey: string;
  disabled?: boolean;
  /** false leaves out the Feedback box and its line (a freestyle chat: the message box is the reply) */
  feedback?: boolean;
  /** the followed version: what the panel shows while the viewer has picked none; default the newest */
  follow?: number;
  /** with onPick, the parent holds the picked version (null: following) */
  picked?: number | null;
  onPick?: (version: number | null) => void;
})
```
- `followed = (follow !== undefined && list.find((m) => m.version === follow)) || newest`.
- **Controlled** (`onPick` given): `shown = (picked != null && list.find((m) => m.version === picked)) || followed`. `pick(v)` calls `onPick(v === followed.version ? null : v)`. The "vN is ready" button is never drawn.
- **Uncontrolled**: as today, but with `followed` in place of `newest` in `shown`, in `pick` and in `ready` (`ready = viewing && followed.version > viewing.seen ? followed : undefined`; `seen: followed.version`).
- The count stays `v{shown.version} of {newest.version}`.
- The Feedback block renders only when `feedback && canAct`. The Approve button and "Older version" are unchanged.

### E. `ActivityThread` contract
- A new optional prop: `mockupPanel?: number`, "the version whose `mockup.shown` row carries the mockup panel (a freestyle chat)".
- State without an effect, so the picked version drops when the prop changes:
  ```ts
  const [pickedFor, setPickedFor] = useState<{ panel: number; version: number } | null>(null);
  const picked = mockupPanel !== undefined && pickedFor?.panel === mockupPanel ? pickedFor.version : null;
  const pickVersion = (v: number | null) => setPickedFor(v === null || mockupPanel === undefined ? null : { panel: mockupPanel, version: v });
  ```
- In the map, before `describeGitEvent`, when `mockupPanel !== undefined && kind === "mockup.shown"`, and with `v = num(data.version)` and `text = describeEvent(...)`:
  - If `v === mockupPanel`: `<EventRow key at text lead={null} below={<div id="chat-mockup-panel" data-mockup-panel className="mt-2"><MockupPanel taskKey={taskKey} feedback={false} follow={mockupPanel} picked={picked} onPick={pickVersion} /></div>} />`.
  - Otherwise: `<EventRow key at text lead={null}>` with the child ` <button type="button" className="ml-1 text-cyan-ink underline" aria-label={`View mockup v${v}`} onClick={() => { pickVersion(v); document.getElementById("chat-mockup-panel")?.scrollIntoView?.({ block: "nearest" }); }}>View</button>`.
- Import `MockupPanel` from `@/components/workflow/MockupPanel` and `useState` from `react`.

### F. `RoundSections` logic
```ts
const freestyle = chat.mode === "freestyle";
// the followed version: the newest shown mockup; a question mockup is drawn in its question card (MC-290)
const followed = [...(mockups.data ?? [])].reverse().find((m) => !m.from_question);
const rowLoaded = !!followed && (activity.data ?? []).some((i) => i.kind === "mockup.shown" && i.data?.version === followed.version);
const inThread = freestyle && rowLoaded;
const topSection = freestyle ? !!followed && activity.data !== undefined && !rowLoaded : (mockups.data?.length ?? 0) > 0;
```
- The top section renders when `topSection` is true: `<MockupPanel taskKey={key} disabled={closed} {...(freestyle ? { feedback: false, follow: followed!.version } : {})} />`.
- `ActivityThread` gets `mockupPanel={inThread ? followed!.version : undefined}`.

### G. Fake-agent scenario (`chat-mockups.spec.ts`)
```ts
const KEY = "CHM-1";
const FREESTYLE = "# Freestyle: do what the person asks, one turn at a time";
const HTML = (label: string) => `<!doctype html><html><body><h1>${label}</h1></body></html>`;
const CHOICES_HTML = `<!doctype html><html><body><button data-megoo-choice="a">Compact</button><button data-megoo-choice="b">Roomy</button></body></html>`;
const SCENARIO = [
  onPrompt(FREESTYLE,
    onPrompt("Show me a mockup of the settings page",
      mcp("show_mockup", { key: KEY, html: HTML("Settings v1"), title: "Settings" }),
      say("Here is v1 of the settings page.")),
    onPrompt("Make the header bigger",
      mcp("show_mockup", { key: KEY, html: HTML("Settings v2"), title: "Bigger header" }),
      mcp("ask_human", { key: KEY, question: "Which density?", choices: [{ id: "a", label: "Compact", recommended: true }, { id: "b", label: "Roomy" }],
        mockup_html: CHOICES_HTML, mockup_title: "Density", mockup_choices: ["a", "b"] }),
      say("v2 has a bigger header; pick a density.")),
  ),
];
```

## Steps

### 1. Allow show_mockup in freestyle runs, with tests
See the step detail.

### 2. Teach the freestyle methodology text about mockups
See the step detail.

### 3. Mockups list says which came with a question (from_question)
See the step detail.

### 4. MockupPanel: optional feedback, follow, picked and onPick inputs
See the step detail.

### 5. ActivityThread: draw the mockup panel in the newest shown mockup's row
See the step detail.

### 6. RoundSections: a freestyle chat puts its mockup panel in the thread
See the step detail.

### 7. Playwright: a freestyle chat's agent shows mockups in the thread
See the step detail.

(Each step's full detail is the same text as in the `steps` array, below.)

## Final verification
- Backend, from `backend/`: `megoocolab-runner services run test -- uv run pytest -q -n auto`
- Frontend, from `frontend/`: `npm test`, `npx tsc --noEmit` and `npm run lint`
- E2E, from `frontend/`: `megoocolab-runner services run e2e -- npx playwright test e2e/chat-mockups.spec.ts e2e/cards.spec.ts e2e/mockups.spec.ts e2e/workflow.spec.ts`. The last two check that the task page and brainstorm are unchanged.
- By hand: in a freestyle chat, ask "show me a mockup of X". v1 appears in the thread; the next request shows v2 in the panel's new row, and v1's row has View.
