# MC-254 implementation plan: a keycap in the send button shows that Ctrl/⌘+Enter sends

## Goal

Every send box shows a `Ctrl ↵` / `⌘ ↵` keycap inside its send button (hidden below 768 px), and Ctrl/⌘+Enter does exactly what that button does in all ten send boxes. The design / plan review comment is left out.

## Architecture

A small module `frontend/src/lib/keys.ts` holds the shortcut check, the Mac check, the label and a helper that submits a textarea's form. A `SendButton` component (`frontend/src/components/ui/SendButton.tsx`) wraps `Button`, adds `aria-keyshortcuts` and renders the `aria-hidden` keycap; the Mac check is read with `useSyncExternalStore` so server and first client render agree. Each send box computes one `canSend` value, uses it for `disabled={!canSend}` and as the first line of its send handler (`if (!canSend) return`), so the shortcut can never do more than the button (this also fixes today's double send).

## Conventions for every step

- Work in `frontend/`. Paths below are relative to `frontend/` unless they start with `frontend/`.
- Test first: write the tests, run them, watch them fail for the stated reason, implement, run again.
- Per-step checks (all from `frontend/`): `npx vitest run <the step's test files>`, `npx tsc --noEmit`, `npx eslint <the step's changed files>`. Don't run Prettier; don't reformat untouched code.
- One commit per step, Conventional Commits with `(MC-254)`, ending with the line `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- Shortcut tests use `fireEvent.keyDown(textarea, { key: "Enter", ctrlKey: true })` (and `metaKey: true`). jsdom 30 has `form.requestSubmit()`.
- "A second press during a send doesn't send again": make the POST (or the `onSubmit` / `onSend` prop) return a promise that never resolves (`new Promise(() => {})`), press the shortcut twice, assert exactly one call. `fireEvent` wraps each event in `act`, so `busy` is already rendered before the second press.
- Keycap assertion: `expect(button.querySelector("kbd")).toHaveTextContent("Ctrl ↵")`. Button lookups by role and name keep working because the keycap is `aria-hidden` (excluded from the accessible name).
- Not changed: placeholders, button labels, layout, `SearchBox.tsx`, `DocumentView.tsx`'s code.

## Playwright audit (done while planning)

The design asked to check the e2e specs for send buttons matched by their full text. All send-button locators in `frontend/e2e/` are role-and-name (`getByRole("button", { name: "Comment" })` in `foundation.spec.ts:101` and `notifications.spec.ts:124`; the rest the same form). `task-page.spec.ts:99`'s `getByText("Comment 2")` matches a comment body, not a button. No spec needs a change and no new spec is added.

## File map

| File | Status | Responsibility |
| --- | --- | --- |
| `src/lib/keys.ts` | new | `isSendShortcut`, `isMac`, `sendShortcutLabel`, `SEND_KEYSHORTCUTS`, `submitOnSendShortcut` |
| `src/lib/__tests__/keys.test.ts` | new | unit tests of the above |
| `src/components/ui/SendButton.tsx` | new | `Button` + `aria-keyshortcuts` + keycap |
| `src/components/ui/__tests__/SendButton.test.tsx` | new | keycap text, name, attribute, classes, props pass-through |
| `src/components/task/CommentBox.tsx` | modify | `canSend`, `submitOnSendShortcut`, `SendButton` |
| `src/components/chats/ChatComposer.tsx` | modify | same |
| `src/components/workflow/QuestionCard.tsx` | modify | `isSendShortcut`; shortcut on the form branch; `SendButton` ×2 |
| `src/components/questions/AnswerForm.tsx` | modify | `canSend`, shortcut, `SendButton` |
| `src/components/questions/AskQuestion.tsx` | modify | check-then-ask shortcut, `SendButton` ×2 |
| `src/components/kb/drafts/DraftConversation.tsx` | modify | `canSend`, shortcut, `SendButton` |
| `src/components/workflow/MockupPanel.tsx` | modify | busy guard in `sendFeedback`, shortcut, `SendButton` ×2 |
| `src/components/memory/AskMemory.tsx` | modify | `canSend`, shortcut, `SendButton` |
| `src/components/chats/NewChatDialog.tsx` | modify | `canSend`, shortcut, `SendButton` (Cancel stays `Button`) |
| tests: `task/__tests__/CommentBox.test.tsx`, `chats/__tests__/ChatParts.test.tsx`, `workflow/__tests__/QuestionCard.test.tsx`, `questions/__tests__/Questions.test.tsx`, `kb/drafts/__tests__/DraftConversation.test.tsx`, `workflow/__tests__/MockupPanel.test.tsx`, `workflow/__tests__/DocumentView.test.tsx`, `memory/__tests__/Memory.test.tsx`, `chats/__tests__/NewChatDialog.test.tsx` (all under `src/components/`) | modify | per-box tests |

## Reference code

### `src/lib/keys.ts`

```ts
import type { KeyboardEvent } from "react";

/** Ctrl+Enter or ⌘+Enter: sends what a send box holds. Both work on every platform. */
export function isSendShortcut(e: { key: string; ctrlKey: boolean; metaKey: boolean }): boolean {
  return e.key === "Enter" && (e.ctrlKey || e.metaKey);
}

/** The header search button's check: a Mac, an iPhone or an iPad. */
export function isMac(userAgent: string): boolean {
  return /Mac|iPhone|iPad/.test(userAgent);
}

/** What the send button's keycap reads. */
export function sendShortcutLabel(mac: boolean): string {
  return mac ? "⌘ ↵" : "Ctrl ↵";
}

/** For a send button's `aria-keyshortcuts`. */
export const SEND_KEYSHORTCUTS = "Control+Enter Meta+Enter";

/** A textarea's onKeyDown inside a <form>: the send shortcut submits the form, as its send button would. */
export function submitOnSendShortcut(e: KeyboardEvent<HTMLTextAreaElement>) {
  if (!isSendShortcut(e)) return;
  e.preventDefault();
  e.currentTarget.form?.requestSubmit();
}
```

### `src/components/ui/SendButton.tsx`

```tsx
"use client";

import { useSyncExternalStore, type ComponentProps } from "react";

import { Button } from "@/components/ui/Button";
import { isMac, SEND_KEYSHORTCUTS, sendShortcutLabel } from "@/lib/keys";

const noChanges = () => () => undefined;
const readMac = () => isMac(navigator.userAgent);

/** A send box's send button: its label, then a keycap showing that Ctrl/⌘+Enter sends. The keycap is decorative
 * (the name stays the label; the shortcut is announced by aria-keyshortcuts) and hidden on phones. */
export function SendButton({ children, ...props }: ComponentProps<typeof Button>) {
  const mac = useSyncExternalStore(noChanges, readMac, () => false);
  return (
    <Button aria-keyshortcuts={SEND_KEYSHORTCUTS} {...props}>
      {children}
      <kbd
        aria-hidden
        className="rounded border border-current/50 px-1 py-0.5 font-mono text-[11px] leading-none font-normal tracking-normal normal-case max-md:hidden"
      >
        {sendShortcutLabel(mac)}
      </kbd>
    </Button>
  );
}
```

### `AskQuestion` key handler (step 6)

```tsx
const canCheck = !busy && !!project && !!body.trim();
const canAsk = !busy;
// before the check the shortcut checks (the form's submit); once the suggestions show, it asks
const onSendShortcut = (e: KeyboardEvent<HTMLTextAreaElement>) => {
  if (suggestions === null) return submitOnSendShortcut(e);
  if (!isSendShortcut(e)) return;
  e.preventDefault();
  if (canAsk) void ask();
};
```
Both textareas (`#q-body`, `#q-context`) get `onKeyDown={onSendShortcut}`. The form's `onSubmit` becomes `e.preventDefault(); if (!canCheck) return; void check();`. Check button: `<SendButton type="submit" disabled={!canCheck}>`; Ask anyway: `<SendButton onClick={() => void ask()} disabled={!canAsk}>`.

### `QuestionCard` form branch (step 5)

```tsx
const onSendShortcut = (send: () => void) => (e: KeyboardEvent<HTMLDivElement>) => {
  if (!isSendShortcut(e)) return;
  e.preventDefault(); // keeps the browser from also clicking a focused button
  send();
};
```
The choice branch's `div` gets `onKeyDown={onSendShortcut(sendSelected)}` (replacing the inline check, keeping its comment); the form branch's outer `div className="space-y-2"` gets `onKeyDown={onSendShortcut(sendForm)}`. `send()` already returns while `busy`; `sendForm` / `sendSelected` already return when not ready.

## Steps

### 1. Add the send-shortcut helpers in `lib/keys.ts`

Files: create `src/lib/keys.ts` and `src/lib/__tests__/keys.test.ts`.

Tests first (`keys.test.ts`, vitest `describe`/`it`/`expect`):
- `isSendShortcut`: true for `{key:"Enter", ctrlKey:true, metaKey:false}` and `{key:"Enter", ctrlKey:false, metaKey:true}`; false for plain Enter, Shift+Enter (`{key:"Enter", ctrlKey:false, metaKey:false, shiftKey:true}`), and `{key:"a", ctrlKey:true}`.
- `isMac`: true for a macOS Safari UA (`Mozilla/5.0 (Macintosh; Intel Mac OS X 14_5) …`), an iPhone UA and an iPad UA; false for a Windows Chrome UA and a Linux Firefox UA (`X11; Linux x86_64`).
- `sendShortcutLabel(true) === "⌘ ↵"`, `sendShortcutLabel(false) === "Ctrl ↵"`.
- `SEND_KEYSHORTCUTS === "Control+Enter Meta+Enter"`.
- `submitOnSendShortcut`: render `<form onSubmit={spy}><textarea onKeyDown={submitOnSendShortcut} aria-label="t"/></form>` with `@testing-library/react`; Ctrl+Enter calls the submit spy once and the keydown is default-prevented (`fireEvent.keyDown` returns `false`); plain Enter calls nothing.

Run: `npx vitest run src/lib/__tests__/keys.test.ts` → fails (module `@/lib/keys` not found).
Implement `keys.ts` exactly as in the plan's Reference code.
Run again → passes. Then `npx tsc --noEmit` and `npx eslint src/lib/keys.ts src/lib/__tests__/keys.test.ts`.

Commit: `feat(frontend): send-shortcut helpers for send boxes (MC-254)`

### 2. Add the SendButton component with the keycap

…(see steps array; same text)…

## Final verification

From `frontend/`:
- `npx tsc --noEmit`
- `npx eslint` (whole frontend, as `npm run lint`)
- `npm test` (Vitest; it runs its files in parallel workers by default; this is the full suite in the form AGENTS.md documents)

Playwright is not changed by this task (audit above). Optionally, to confirm: `megoocolab-runner services run e2e -- npx playwright test e2e/foundation.spec.ts e2e/notifications.spec.ts e2e/chats.spec.ts e2e/questions.spec.ts e2e/forms.spec.ts` (known flakes: workflow.spec, ask-projects/mobile; rerun once before treating a failure as real).

By hand (optional): at ≥768 px every send button listed in the design table shows `Ctrl ↵` (`⌘ ↵` on a Mac); below 768 px none does; the review comment's Approve / Reject show no keycap and Ctrl+Enter there does nothing.
