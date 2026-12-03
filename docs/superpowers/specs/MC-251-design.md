# MC-251: a choice is selected first, then sent with Send answer

## Goal

Clicking a choice on an agent's question only selects it. Nothing reaches the agent until the person presses **Send answer** (or ⌘/Ctrl+Enter), so a mis-click can be corrected.

## Decisions

| Decision | Chosen | Why, and what was rejected |
| --- | --- | --- |
| What a choice click does | It selects the choice, with today's highlight (`aria-pressed`, cyan border). | The task's request. The card already has the `selected` state and a **Send answer** button bound to it, so no new UI is needed. |
| Clicking the selected choice again | It stays selected. | A toggle would let a double-click leave nothing selected. To change the answer, the person clicks another choice or **Other**. |
| Keyboard shortcut | ⌘/Ctrl+Enter sends on choice questions only (your answer). | It matches the comment box and the chat composer. Rejected: the same shortcut on form questions (the task says to leave the form path alone) and no shortcut (keyboard users would have to tab to the button). |
| What the shortcut sends | The highlighted choice, not the focused button. | A person can tab to another choice without selecting it. Sending the focused one would bring back the surprise this task removes. |
| Hint text for the shortcut | None. | The comment box and chat composer show none either. |

## Architecture

One component changes: `frontend/src/components/workflow/QuestionCard.tsx`. It is rendered only by `frontend/src/components/task/ActivityThread.tsx`, so the task page, the task drawer and chats all get the fix.

In the choice branch of the card (the `answerable` branch without a form):

- **Choice buttons.** `onClick` becomes `() => setSelected(c.id)` instead of `() => void send({ choice: c.id })`. The **Other** button already works this way.
- **Send answer.** Unchanged. `ready` keeps it disabled until a choice is selected, or until text is typed under **Other**, and `sendSelected` sends the selection.
- **Shortcut.** The branch's wrapping `div` gets an `onKeyDown`. On Enter with `metaKey` or `ctrlKey` it calls `preventDefault()` and then `sendSelected()`. `preventDefault` stops the browser from also clicking the focused choice button. The handler covers the choice buttons, **Other** and the own-words box, because their key events bubble to it.

Not changed:

- the recommended-first ordering;
- the mockup preselect (`preselect`);
- the form branch (`sendForm`, its own-words box and its button);
- `send`, the answer endpoint and the backend;
- Telegram, which only links to the task.

## Data and interfaces

None. The request is still `POST /api/tasks/{key}/questions/{id}/answer` with `{choice}` or `{text, image_ids?}`.

## Error handling and edge cases

- **Nothing selected.** **Send answer** is disabled and the shortcut does nothing (`sendSelected` returns when `ready` is false).
- **Other with no text, or an image still uploading.** Same: not ready, nothing is sent.
- **While an answer is being sent.** The choice buttons and **Send answer** are disabled as today, and `send` ignores a second call, so the shortcut cannot send twice.
- **Someone else answered first (409).** The card still shows "Someone already answered." and the thread refetches. This now happens on **Send answer**, not on the choice click.
- **A choice the mockup declares but the question does not.** Unchanged: it is preselected, shown as "Selected in the mockup: …", and sent by **Send answer** or the shortcut.
- **Text typed under Other, then a choice clicked.** The choice becomes the selection and the text stays in the box if the person returns to **Other**. This is how **Other** behaves today.
- **Plain Enter or Space on a focused choice.** It selects that choice, as a click does. It does not send.
- **A viewer who cannot answer, a read-only view, an answered or withdrawn question.** Unchanged: no buttons are shown.

## Testing

Vitest, in `frontend/src/components/workflow/__tests__/QuestionCard.test.tsx`, written before the change.

New tests:

- clicking a choice sets `aria-pressed` on it and does not call the answer API;
- **Send answer** then posts `{choice: <that id>}` to the answer URL;
- selecting one choice and then another sends the last one;
- **Send answer** is disabled while nothing is selected;
- clicking the selected choice again keeps it selected;
- Ctrl+Enter and ⌘+Enter send the selected choice, also when another choice button has the focus;
- Ctrl+Enter with nothing selected, and with **Other** selected but empty, sends nothing;
- Ctrl+Enter in the own-words box sends the typed text;
- Ctrl+Enter on a form question sends nothing.

Existing tests to update, because they answer by clicking a choice:

- "sends the choice id as soon as one of its own choice buttons is clicked" is replaced by the new tests above;
- "says someone already answered on a 409" selects, then presses **Send answer**;
- "tells the thread after an answer, also when it conflicts" does the same.

Playwright: no spec answers by clicking a choice. `workflow.spec.ts` preselects through the mockup and presses **Send answer**; `agents.spec.ts`, `chats.spec.ts` and `secrets.spec.ts` do not answer through a choice. The plan repeats this search before the build, and updates any spec it finds.

Checks: the focused Vitest file, then `npx tsc --noEmit` and eslint, and the full suite at the points the project's rules set.

## Out of scope

- The shortcut on form questions.
- A change to the highlight or the layout of the choices.
- Answering a question from Telegram.
- Letting brainstorm ask several questions in one round (the other half of MC-246).
- The release note, which is written at release time.
