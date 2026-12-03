# MC-251 implementation plan: a choice is selected first, then sent with Send answer

## Goal
Clicking a choice on an agent's question only selects it; the answer is sent only by **Send answer** or ⌘/Ctrl+Enter.

## Architecture
One component changes: `frontend/src/components/workflow/QuestionCard.tsx` (rendered by `frontend/src/components/task/ActivityThread.tsx`, so the task page, the drawer and chats all get the fix). In the choice branch (`answerable` without `q.form`, the `<div className="space-y-2">` at ~L161), each choice button's `onClick` becomes `() => setSelected(c.id)`, and that wrapping `div` gets an `onKeyDown` that, on Enter with `metaKey` or `ctrlKey`, calls `e.preventDefault()` and then the existing `sendSelected()`. `ready`, `sendSelected`, `send`, `preselect`, the recommended-first sort and the whole form branch stay as they are.

## File map
| File | Change |
| --- | --- |
| `frontend/src/components/workflow/QuestionCard.tsx` | choice click selects (step 1); ⌘/Ctrl+Enter on the choice branch's wrapper (step 2) |
| `frontend/src/components/workflow/__tests__/QuestionCard.test.tsx` | new select/send tests, two updated tests, one replaced test (step 1); shortcut tests (step 2) |

Playwright: searched `frontend/e2e/` before writing this plan. Only `workflow.spec.ts` answers a choice question, and it preselects through the mockup and presses **Send answer** (L389–402; the probe at L668–680 only checks `aria-pressed` and the disabled/enabled button). `agents.spec.ts` asks a choice question but only checks it is visible (L195); `chats.spec.ts` and `secrets.spec.ts` ask with `choices: []` and answer by typing; `forms.spec.ts` uses a form. No spec changes. Step 1 repeats the search.

All commands below run from `frontend/`.

## Steps

### 1. A choice click only selects it; Send answer sends the selection

**Search first:** `grep -rnE 'Send answer|aria-pressed|ask_human' e2e` — confirm no spec clicks a choice button to answer (see the file map). If one does, add a click on `getByRole("button", { name: "Send answer" })` after the choice click in that spec.

**Tests first**, in `src/components/workflow/__tests__/QuestionCard.test.tsx`, inside `describe("QuestionCard")`:

Replace the test "sends the choice id as soon as one of its own choice buttons is clicked" (L86–92) with:

```tsx
it("a choice click only selects it; nothing is sent", async () => {
  const { answers } = setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  expect(screen.getByRole("button", { name: /SQLite/ })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: /Postgres/ })).toHaveAttribute("aria-pressed", "false");
  await act(() => new Promise((r) => setTimeout(r, 50)));
  expect(answers()).toHaveLength(0);
});

it("Send answer sends the selected choice", async () => {
  const { answers, sentBody } = setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
  await waitFor(() => expect(answers()).toHaveLength(1));
  expect(answers()[0][0]).toBe("/api/tasks/PAY-1/questions/q1/answer");
  expect(sentBody()).toEqual({ choice: "sqlite" });
});

it("changing the selection before Send sends the last one", async () => {
  const { answers, sentBody } = setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  fireEvent.click(screen.getByRole("button", { name: /Postgres/ }));
  expect(screen.getByRole("button", { name: /SQLite/ })).toHaveAttribute("aria-pressed", "false");
  fireEvent.click(screen.getByRole("button", { name: "Send answer" }));
  await waitFor(() => expect(answers()).toHaveLength(1));
  expect(sentBody()).toEqual({ choice: "pg" });
});

it("Send answer is disabled while nothing is selected", () => {
  setup();
  expect(screen.getByRole("button", { name: "Send answer" })).toBeDisabled();
});

it("clicking the selected choice again keeps it selected", () => {
  setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  expect(screen.getByRole("button", { name: /SQLite/ })).toHaveAttribute("aria-pressed", "true");
  expect(screen.getByRole("button", { name: "Send answer" })).toBeEnabled();
});
```

Update "says someone already answered on a 409" (L120–124) and "tells the thread after an answer, also when it conflicts" (L210–215): after `fireEvent.click(screen.getByRole("button", { name: /SQLite/ }))` add `fireEvent.click(screen.getByRole("button", { name: "Send answer" }));`.

**Run:** `npx vitest run src/components/workflow/__tests__/QuestionCard.test.tsx`. Expected failures: "a choice click only selects it" (one answer was posted, and `aria-pressed` stays false), "changing the selection…" (posts sqlite at once), "clicking the selected choice again…" (aria-pressed false).

**Implement** in `src/components/workflow/QuestionCard.tsx`, the choice button (~L169):

```tsx
onClick={() => setSelected(c.id)}
```
(was `onClick={() => void send({ choice: c.id })}`). Nothing else changes.

**Run again:** the same vitest command passes; then `npx tsc --noEmit` and `npx eslint src/components/workflow/QuestionCard.tsx src/components/workflow/__tests__/QuestionCard.test.tsx` are clean.

**Commit:** `fix(questions): a choice click only selects it; Send answer sends it (MC-251)` with a body explaining that a mis-clicked choice used to reach the agent at once.

### 2. ⌘/Ctrl+Enter sends the selected choice on choice questions

**Tests first**, same file, inside `describe("QuestionCard")`:

```tsx
it("Ctrl+Enter and ⌘+Enter send the selected choice, also when another choice has the focus", async () => {
  const { answers, sentBody } = setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  const pg = screen.getByRole("button", { name: /Postgres/ });
  pg.focus();
  // false: the default (clicking the focused button) is prevented
  expect(fireEvent.keyDown(pg, { key: "Enter", ctrlKey: true })).toBe(false);
  await waitFor(() => expect(answers()).toHaveLength(1));
  expect(sentBody()).toEqual({ choice: "sqlite" });
  expect(pg).toHaveAttribute("aria-pressed", "false");
  cleanup();
  const meta = setup();
  fireEvent.click(screen.getByRole("button", { name: /Postgres/ }));
  fireEvent.keyDown(screen.getByRole("button", { name: /SQLite/ }), { key: "Enter", metaKey: true });
  await waitFor(() => expect(meta.answers()).toHaveLength(1));
  expect(meta.sentBody()).toEqual({ choice: "pg" });
});

it("Ctrl+Enter sends nothing with nothing selected, or with Other selected but empty", async () => {
  const { answers } = setup();
  fireEvent.keyDown(screen.getByRole("button", { name: /SQLite/ }), { key: "Enter", ctrlKey: true });
  fireEvent.click(screen.getByRole("button", { name: "Other" }));
  fireEvent.keyDown(screen.getByLabelText("Your answer"), { key: "Enter", ctrlKey: true });
  await act(() => new Promise((r) => setTimeout(r, 50)));
  expect(answers()).toHaveLength(0);
});

it("Ctrl+Enter in the own-words box sends the typed text", async () => {
  const { answers, sentBody } = setup();
  fireEvent.click(screen.getByRole("button", { name: "Other" }));
  const box = screen.getByLabelText("Your answer");
  fireEvent.change(box, { target: { value: " MySQL " } });
  fireEvent.keyDown(box, { key: "Enter", ctrlKey: true });
  await waitFor(() => expect(answers()).toHaveLength(1));
  expect(sentBody()).toEqual({ text: "MySQL" });
});

it("plain Enter on a choice does not send", async () => {
  const { answers } = setup();
  fireEvent.click(screen.getByRole("button", { name: /SQLite/ }));
  fireEvent.keyDown(screen.getByRole("button", { name: /SQLite/ }), { key: "Enter" });
  await act(() => new Promise((r) => setTimeout(r, 50)));
  expect(answers()).toHaveLength(0);
});
```

Inside `describe("QuestionCard with a form")`:

```tsx
it("Ctrl+Enter on a form question sends nothing", async () => {
  const { answers } = setup(formQuestion);
  await userEvent.type(await screen.findByLabelText("Release name"), "v1");
  await waitFor(() => expect(send()).toBeEnabled());
  fireEvent.keyDown(screen.getByLabelText("Release name"), { key: "Enter", ctrlKey: true });
  fireEvent.click(screen.getByRole("button", { name: "Answer in your own words instead" }));
  fireEvent.change(screen.getByLabelText("Your answer"), { target: { value: "Call it v1" } });
  fireEvent.keyDown(screen.getByLabelText("Your answer"), { key: "Enter", ctrlKey: true });
  await act(() => new Promise((r) => setTimeout(r, 50)));
  expect(answers()).toHaveLength(0);
});
```

**Run:** `npx vitest run src/components/workflow/__tests__/QuestionCard.test.tsx`. Expected failures: the Ctrl/⌘+Enter test (no answer posted, `keyDown` returns true) and the own-words Ctrl+Enter test. The "nothing" tests already pass (they guard the change).

**Implement** in `QuestionCard.tsx`, the choice branch's wrapping div (the `<div className="space-y-2">` right after `) : answerable ? (`, ~L161; not the form branch's div):

```tsx
<div
  className="space-y-2"
  // ⌘/Ctrl+Enter sends the highlighted choice, not the focused button; preventDefault keeps the browser from clicking that button too
  onKeyDown={(e) => {
    if (e.key !== "Enter" || !(e.metaKey || e.ctrlKey)) return;
    e.preventDefault();
    sendSelected();
  }}
>
```

`sendSelected` already returns when `!ready`, and `send` returns while `busy`, so no other guard is needed. No hint text is added.

**Run again:** the vitest command passes; `npx tsc --noEmit` and `npx eslint src/components/workflow/QuestionCard.tsx src/components/workflow/__tests__/QuestionCard.test.tsx` are clean.

**Commit:** `feat(questions): ⌘/Ctrl+Enter sends the selected choice (MC-251)` with a body explaining it gives keyboard users a way to send now that a click only selects, and that it sends the highlighted choice rather than the focused one.

## Final verification
From `frontend/`:
- `npm test` (Vitest, runs files in parallel by default) — the whole frontend suite;
- `npx tsc --noEmit`;
- `npx eslint src/components/workflow/QuestionCard.tsx src/components/workflow/__tests__/QuestionCard.test.tsx`;
- the browser spec that answers a choice question: `megoocolab-runner services run e2e -- npx playwright test e2e/workflow.spec.ts --reporter=line` (workflow.spec is a known flake; rerun once on failure).

Backend and runner are untouched, so their suites do not need to run for this change.
