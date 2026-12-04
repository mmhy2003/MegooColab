# MC-254: a keycap in the Send button shows that Ctrl+Enter sends

## Goal

Every send box shows a small keycap inside its send button (`Ctrl ↵`, or `⌘ ↵` on a Mac), so people can discover that Ctrl/⌘+Enter sends. The shortcut, which works today only in task comments, chat and choice questions, works the same way in eight more places.

The approved look is mockup v2.

## Terms

- **Send box**: a textarea whose main action sends a message. Avoid "editor" (that is long text where Enter means a new line) and "input".
- **Send button**: the button that sends what the send box holds, whatever its label (Send, Comment, Send answer, Ask…).
- **Send shortcut**: Enter pressed with Ctrl or ⌘. Avoid "hotkey".
- **Keycap**: the small bordered chip inside the send button that shows the send shortcut. It is the send hint of this task. Avoid "hint line", "tooltip" and "badge".

## Decisions

No decision here is hard to reverse, so none is locked.

- **Style: C, the keycap inside the send button** (Mohamed's pick from mockup v1). Rejected: A, a muted line next to Send (my lean; takes room in the row); B, in the placeholder (gone at the first typed letter); D, shown only on focus (not seen before clicking in).
- **Keycap text**: `Ctrl ↵` on Windows and Linux, `⌘ ↵` on a Mac. "Ctrl" is spelled out, not shown as ⌃ (confirmed with v2).
- **Phones**: the keycap is hidden below 768 px (`max-md:hidden`), so a phone looks as it does today (confirmed with v2). The shortcut itself stays active at every width.
- **Boxes** (Mohamed's form answer): all the listed boxes get the shortcut and the keycap, except the design / plan review comment. See the table in Architecture.
- **Form questions get the shortcut too.** This reopens MC-251's "choice questions only", which Mohamed agreed to: every **Send answer** button now looks and behaves the same. MC-251 had left forms out only because its task said to leave the form path alone.
- **Review comment (`DocumentView.tsx`) is left out.** It has two buttons, Approve and Reject. A shortcut can't say which one is meant, and a wrong guess approves or rejects a document.
- **Ask a project**: the shortcut presses the button that is showing, **Check for existing answers** first and **Ask anyway** after the check, and the keycap is on that button (confirmed with v2).
- **Accessibility**: the keycap is `aria-hidden`, so the button's name stays "Send" for screen readers and for tests; the button carries `aria-keyshortcuts="Control+Enter Meta+Enter"` (confirmed with v2). Both keys are listed on every platform because both work on every platform.
- **The shortcut does exactly what the button does**, and nothing while the button is disabled. This also fixes a double send that exists today (see Verified facts).
- **One component, `SendButton`**, instead of the task's suggested `<SendHint />`. With style C the hint lives in the button, so one component carries the keycap and the `aria-keyshortcuts` attribute and no box can forget one of them.
- **Mac detection** follows the header search button: `/Mac|iPhone|iPad/` on `navigator.userAgent`, not `navigator.platform` (deprecated) or `userAgentData` (not in Safari or Firefox).
- **Placeholders and button labels don't change.**

## Verified facts

- The send shortcut exists in three places, each with its own copy of the check `e.key === "Enter" && (e.metaKey || e.ctrlKey)`: `components/task/CommentBox.tsx` (L189), `components/chats/ChatComposer.tsx` (L63) and `components/workflow/QuestionCard.tsx` (L165, choice questions only). Paths here are under `frontend/src`.
- **Double send today.** In `CommentBox.tsx` the form's `onSubmit` checks the text, the image upload and `blocked`, but not `busy`; `ChatComposer.tsx`'s `send` doesn't check `busy` either. The shortcut calls `form.requestSubmit()`, which doesn't look at the disabled button, so a second quick Ctrl+Enter sends the message again.
- The same gap is in the boxes that get the shortcut now: `AnswerForm.tsx`, `DraftConversation.tsx` and `NewChatDialog.tsx` guard nothing in their submit handlers (only the button is disabled), `AskMemory.tsx` and `AskQuestion.tsx` rely on `required` and don't check `busy`, and `MockupPanel.tsx`'s `act` doesn't check `busy`.
- `QuestionCard.tsx` is already safe: `sendSelected` checks `ready`, `sendForm` checks `formReady`, and `send` returns while `busy`.
- A test pins that Ctrl+Enter sends nothing on a form question (`components/workflow/__tests__/QuestionCard.test.tsx`, about L388). It changes with this design.
- No test covers the shortcut in `CommentBox` or `ChatComposer` today.
- The app already has one key chip: the header search button in `components/search/SearchBox.tsx` (`rounded border border-line bg-surface-2 px-1.5 py-0.5 font-mono text-[11px] leading-none`, hidden on phones), with the Mac check above.
- Reading a browser value safely during render is done with `useSyncExternalStore(noChanges, read, () => fallback)` in `components/notifications/SoundSetting.tsx` and `PushDevices.tsx`. The keycap uses the same pattern, so server and first client render agree.
- `Button` (`components/ui/Button.tsx`) has three variants (primary, ghost, danger), is `inline-flex` with `gap-2`, and is uppercase with wide tracking. The comment box overrides it to violet for "Send to agent".
- A form question's inputs render in the same React tree as the card (`components/a2ui`, no separate root or shadow DOM), so their key events bubble to a handler on the card's form branch.
- Tests run on jsdom 30, which has `form.requestSubmit()`.
- Playwright specs press these buttons: `e2e/chats.spec.ts`, `workflow.spec.ts`, `questions.spec.ts`, `forms.spec.ts`, `images.spec.ts`, `secrets.spec.ts`, `cards.spec.ts`, `freestyle.spec.ts`, `mobile.spec.ts`.

## Architecture

Two new files, ten changed components. No backend change.

**`lib/keys.ts`** (new), plain functions:

- `isSendShortcut(e)`: true for Enter with `ctrlKey` or `metaKey`.
- `isMac(userAgent)`: the search button's regex.
- `sendShortcutLabel(mac)`: `"⌘ ↵"` or `"Ctrl ↵"`.
- `SEND_KEYSHORTCUTS`: `"Control+Enter Meta+Enter"`.
- `submitOnSendShortcut(e)`: for a textarea inside a `<form>`. On the send shortcut it calls `preventDefault()` and `e.currentTarget.form?.requestSubmit()`.

**`components/ui/SendButton.tsx`** (new): a `Button` that takes the same props, adds `aria-keyshortcuts={SEND_KEYSHORTCUTS}`, and renders its children followed by the keycap:

- `<kbd aria-hidden>` with `sendShortcutLabel(mac)`, where `mac` comes from `useSyncExternalStore` (false on the server);
- classes: `max-md:hidden rounded border border-current/50 px-1 py-0.5 font-mono text-[11px] leading-none font-normal tracking-normal normal-case`. The border and text take the button's own colour, so it works on the cyan, violet and pink buttons, and it dims with a disabled button.

**Each box** computes one `canSend` value, uses it for the button (`disabled={!canSend}`) and as the first line of its send handler (`if (!canSend) return`). That is what makes the shortcut and the button the same.

| Box | File (under `components/`) | Send button | How the shortcut is wired |
| --- | --- | --- | --- |
| Task comment | `task/CommentBox.tsx` | Comment / Send to agent | The existing key handler ends with `submitOnSendShortcut`. The mention list keeps plain Enter and Tab. |
| Chat | `chats/ChatComposer.tsx` | Send | `onKeyDown={submitOnSendShortcut}` |
| Agent question, choices | `workflow/QuestionCard.tsx` | Send answer | The existing handler, now using `isSendShortcut`. |
| Agent question, form | `workflow/QuestionCard.tsx` | Send answer | The form branch's wrapping `div` gets the same handler, calling `sendForm()`. It covers the form's inputs and the own-words box. |
| Answer it yourself | `questions/AnswerForm.tsx` | Post answer | `submitOnSendShortcut` |
| Ask a project | `questions/AskQuestion.tsx` | Check for existing answers, then Ask anyway | On both textareas: before the check, `submitOnSendShortcut`; once the suggestions show, `ask()`. |
| KB draft request | `kb/drafts/DraftConversation.tsx` | Send | `submitOnSendShortcut` |
| Mockup feedback | `workflow/MockupPanel.tsx` | Send feedback / Request changes | The textarea calls `sendFeedback()`, which returns while `busy`. |
| Ask the memory | `memory/AskMemory.tsx` | Ask | `submitOnSendShortcut` |
| New chat | `chats/NewChatDialog.tsx` | Start chat | `submitOnSendShortcut` |
| Design / plan review comment | `workflow/DocumentView.tsx` | Approve, Reject | **Not changed**: two buttons, no single send action. |

In each changed box the send button becomes a `SendButton`. Other buttons (Cancel, Approve this version, Stop…) stay `Button`.

## Data and interfaces

No model, endpoint or config changes. The only new interfaces are the exports of `lib/keys.ts` and the `SendButton` component above.

## Error handling and edge cases

- **Empty text, an image still uploading, or a send in progress**: the button is disabled and the shortcut does nothing. A second quick Ctrl+Enter can't send twice.
- **Mockup feedback with an empty box**: the buttons there stay enabled and show "Add a comment explaining what should change." when pressed. The shortcut shows the same message.
- **Mention list open in the comment box**: plain Enter and Tab pick a mention, as today. Ctrl/⌘+Enter sends, as today.
- **Form question**: an invalid or untouched form sends nothing. In own-words mode the typed text is sent. `preventDefault` keeps the browser from also clicking a focused button, as on choice questions.
- **Ask a project**: editing the question clears the suggestions (today's behaviour), so the shortcut goes back to checking. While a check or an ask is running the shortcut does nothing.
- **Native validation**: `requestSubmit()` runs it, as a click on the button does, so a missing required project shows the browser's own message.
- **Mac detection wrong or unknown** (server render, unusual user agent): the keycap reads `Ctrl ↵`. Both key combinations work on every platform, so the hint is never false on a keyboard that has a Ctrl key.
- **Phone**: no keycap. A phone with a keyboard attached can still use the shortcut.

## Testing

Vitest, written before each change.

- `lib/__tests__/keys.test.ts`:
  - `isSendShortcut` is true for Ctrl+Enter and ⌘+Enter, false for plain Enter, Shift+Enter and Ctrl with another key;
  - `isMac` and `sendShortcutLabel` for Mac, iPhone, Windows and Linux user agents.
- `components/ui/__tests__/SendButton.test.tsx`:
  - shows `Ctrl ↵`, and `⌘ ↵` with a Mac user agent;
  - the accessible name is the label alone;
  - it has `aria-keyshortcuts`;
  - the keycap carries `max-md:hidden`;
  - `disabled`, `variant` and `className` reach the button.
- In each box's test file (`CommentBox`, `ChatParts` for the composer, `QuestionCard`, `AnswerForm`, `AskQuestion`, `DraftConversation`, `MockupPanel`, `AskMemory`, `NewChatDialog`; a new file where a box has none):
  - the send button holds the keycap;
  - Ctrl+Enter and ⌘+Enter send once;
  - plain Enter doesn't send;
  - the shortcut sends nothing while the button is disabled, and a second press during a send doesn't send again.
- `CommentBox`: Enter with the mention list open picks the mention and doesn't send.
- `QuestionCard`: the test "Ctrl+Enter on a form question sends nothing" is replaced by three: a valid form is sent as data; own-words text is sent as text; an invalid form sends nothing.
- `AskQuestion`: the first shortcut press checks, the second asks.
- `DocumentView`: Ctrl+Enter in the comment neither approves nor rejects, and neither button has a keycap.

Playwright: before the build, search the specs listed above for locators that match a send button by its text rather than by role and name, and fix any that the keycap's text would break. No new spec.

Checks: the focused Vitest files per step, then `npx tsc --noEmit`, eslint and the full Vitest suite at the points the project's rules set.

## Risks

- **A test or spec finds a button by its full text.** The keycap adds text inside the button. Role-and-name lookups are safe because the keycap is `aria-hidden`. A failing locator in Vitest or Playwright would show it.
- **A touch tablet wider than 768 px with no keyboard** shows a keycap it can't use. It is small and harmless; see Deferred.
- **The keycap makes long buttons wider** ("Check for existing answers", "Send to agent"). The rows already wrap (`flex-wrap`); a button dropping to its own line in the narrow task drawer would show it.
- **A form input that uses Ctrl+Enter itself.** None does today. A form question that sends when the person only meant to act inside an input would show it.

## Deferred

- **A shortcut for the design / plan review comment.** Reopen if the box gets a single main action, or if people ask for a way to approve from the keyboard.
- **Hiding the keycap by input type, not width** (a pointer media query). Reopen if tablet users report the keycap as confusing.
- **A tooltip that spells out "Ctrl+Enter to send".** Reopen if people don't understand the `↵` symbol.

## Out of scope

- Editors where Enter means a new line in long text: descriptions, methodology, cron and trigger prompts, secrets.
- The header search button's own chip and Mac check (`SearchBox.tsx`), which stay as they are.
- Changing any placeholder, button label or layout.
- The release note, written at release time.
