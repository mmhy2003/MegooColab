# MC-290: Freestyle chats: the agent can show mockups

This design goes with mockup **v2** ("Freestyle chat: the mockup panel in the thread").

## Goal

In a freestyle chat, when the person asks for a mockup, the agent shows one with `show_mockup`, and later versions appear as v2, v3, …. The newest shown mockup sits in the conversation itself, with the version switcher, and the person can still choose between options by clicking a question mockup and pressing Send.

## Terms

- **Thread**: a chat round's conversation (the "Activity" list). Avoid: feed, timeline.
- **Shown mockup**: a version stored by `show_mockup`. It has no clickable choices. Avoid: live mockup, preview.
- **Question mockup**: a version stored by `ask_human` with `mockup_html`. Its clicks preselect a choice. Avoid: choice mockup.
- **Mockup panel**: the `MockupPanel` component: one frame, the v1 v2 v3 switcher, "Compare with" and "Open full screen". Avoid: viewer, gallery.
- **Followed version**: the version the mockup panel shows while the viewer has picked none.

## Decisions

No decision here is locked: each is cheap to reverse. In the order they matter:

1. **Where the mockup panel is in a freestyle chat: in the thread, in the row of the newest shown mockup** (the human's answer; mockup v2). The "Mockups" section at the top of the round is not drawn in a freestyle chat. The options that lost:
   - *Each version in its own row, older ones folded*: no switcher and no Compare, so comparing means scrolling.
   - *Keep the section at the top and link to it*: a freestyle chat is one long round that follows its bottom, so a new mockup would land far above what the person reads.
   - *A panel pinned beside the conversation*: a new layout for the chat page, its expanded mode and the phone, for one feature.
2. **Rows of older shown mockups stay one line, with a "View" button** that selects that version in the panel and scrolls to it (the human's answer).
3. **The chat's panel has no Feedback box** (the human's answer). The message box is how the person replies. "Approve this version" needs a submitted design, which a freestyle chat never has, so it never shows.
4. **The followed version is the newest shown mockup, not a newer question mockup** (approved with mockup v2, assumed A). A question mockup is drawn once, in its question card, where it is clickable.
5. **The switcher lists every version, question mockups included**, view-only there, as on the task page (approved with mockup v2, assumed B).
6. **"Compare with" is kept** (approved with mockup v2, assumed C).
7. **When a new shown mockup arrives, the panel moves to its row and shows it.** A version the viewer had picked is dropped: in a chat the new row arrives where the person is reading. The task page's "vN is ready" button is not used in the thread.
8. **A panel that can't be in the thread falls back to the top section.** A chat loads its newest 200 thread items and has no "Load earlier". When the newest shown mockup's row is no longer among them, the round draws the "Mockups" section at the top, as today, without the Feedback box. The mockups are never unreachable.
9. **A chat with only question mockups draws no panel.** Each one is in its question card.
10. **The API says which mockups came with a question**: `from_question` on each item of `GET /api/tasks/{key}/mockups`. The followed version (decision 4) and decision 9 then don't depend on which thread items happen to be loaded.
11. **Only freestyle chats change.** Workflow chats and the task page keep the section at the top, with Feedback and Approve. Brainstorm's behaviour is untouched.
12. **No code change for the stage check or for `_design_pending`.** Neither can refuse a freestyle run today (see Verified facts). Tests pin both.
13. **The methodology text gets a `**Mockups.**` paragraph in its Tools section**, in the form the file already uses for `**Forms.**` and `**Cards.**`, not a new heading. It doesn't point to the card or form guides: a mockup is plain HTML and needs neither.
14. **The link keeps its label "Open full screen".** It already opens the mockup in a new tab.

## Verified facts

- `show_mockup` is refused for freestyle only by `TOOL_ROLES["show_mockup"] = {RunRole.brainstorm}` (`backend/app/mcp_server/workflow_tools.py:78`, checked in `_task`).
- The stage check (`wrong_stage`, `workflow_tools.py:307`) is on the personal-token path only. A freestyle turn always calls with a run token and takes the other branch, which has no stage check. A freestyle workflow is in stage `build` (`engine.start_freestyle`, `backend/app/workflow/engine.py:652`), so the check would refuse it if it ever applied.
- `mockups._design_pending` (`backend/app/workflow/mockups.py:33`) is true only when the workflow needs `design_approval`, or when the calling run itself submitted the pending design. A freestyle workflow never needs `design_approval` and a freestyle run can't call `submit_design`, so it is false for a freestyle run even with a stale submitted design on the task.
- A freestyle chat has one round and its mode is fixed when the chat starts (`backend/app/chats/service.py:225`, `chats/schemas.py:31`). So "50 mockups per task" is 50 per freestyle chat (`questions.MAX_MOCKUPS_PER_TASK`, `next_mockup`).
- `ask_human` with `mockup_html` already works from a freestyle run: `ASKING` includes `RunRole.freestyle`, `questions.ask` stores the version through `next_mockup`, and the answer resumes the asking run's role (`questions.deliver`). No test covers it for freestyle.
- The thread already draws a question mockup in its question card, where a click preselects and "Send answer" sends (`frontend/src/components/workflow/QuestionCard.tsx:57-64`, MC-251).
- A chat already draws `MockupPanel`, in a "Mockups" section above the thread, when the round has any mockup (`frontend/src/components/chats/RoundSections.tsx:89`). In the thread a shown mockup is the line "Mockup vN shown: title" (`frontend/src/components/task/ActivityThread.tsx:332`).
- `MockupPanel` shows a Feedback box whenever the viewer can act. With no open question and no pending design it is disabled and says "You can reply when it asks a question or submits the design" (`frontend/src/components/workflow/MockupPanel.tsx:160-190`).
- A new version reaches open pages by itself: `mockup.shown` and `question.asked` are task events, and a task event refetches `["mockups"]` and `["activity"]` (`frontend/src/lib/realtime.ts:29`).
- A chat loads the newest 200 thread items and passes no "Load earlier" (`RoundSections.tsx:45`, `backend/app/tasks/router.py:278`).
- A mockup is served by `GET /api/mockups/{id}/view` to anyone who can read the task's project, with the sandbox CSP (`backend/app/workflow/router.py:397-459`). Nothing there depends on the run's role.
- A changed default text needs its SHA-256 appended to `DEFAULT_HISTORY` (`backend/app/workflow/methodology_history.py`). On startup an install whose text is still an older default gets the new one; a customised text is never touched (`methodology.upgrade_defaults`).
- The freestyle text's Tools section lists `ask_human(key, question, choices?, form?)` without the mockup arguments, and has no `show_mockup` (`backend/app/workflow/methodology_texts/defaults/freestyle.md:22`).
- The first freestyle design left `show_mockup` out on purpose (`docs/superpowers/specs/2026-11-06-freestyle-chats-design.md:80-84`). Two tests assert it: `backend/tests/workflow/test_freestyle_setup.py:22` and the `ALLOWED` table in `backend/tests/mcp/test_workflow_tools.py:83`.
- `frontend/e2e/cards.spec.ts` is the pattern for a freestyle chat with a fake agent that calls an MCP tool (`onPrompt`, `mcp`, `say`).

## Architecture

**Backend**

- `backend/app/mcp_server/workflow_tools.py`: `TOOL_ROLES["show_mockup"]` becomes `{RunRole.brainstorm, RunRole.freestyle}`. The tool's description says "on the task or chat". Nothing else in the tool changes.
- `backend/app/workflow/router.py`: `MockupOut` gets `from_question`; `list_mockups` sets it from the task's questions (one query for the `mockup_id`s).
- `backend/app/workflow/methodology_texts/defaults/freestyle.md`: the Tools list and the new paragraph (below). `methodology_history.py`: the new hash appended to `"freestyle"`.
- `mockups.py`, `questions.py` and `freestyle.py` are unchanged.

**Frontend**

- `MockupPanel` (`components/workflow/MockupPanel.tsx`) gets three optional inputs. Without them it behaves as today.
  - `feedback` (default true): false leaves out the Feedback box and its line.
  - `follow`: the followed version; default the newest version.
  - `picked` and `onPick`: when given, the thread holds which version the viewer picked, so a "View" button outside the panel can set it.
- `ActivityThread` (`components/task/ActivityThread.tsx`) gets one optional input, the version whose row carries the panel. When it is set:
  - the `mockup.shown` row of that version draws its line and, under it, `MockupPanel` with `feedback={false}` and `follow` set to that version;
  - every other `mockup.shown` row draws its line and a "View" button, which picks that version in the panel and scrolls the panel into view;
  - the picked version is dropped when the input changes (decision 7).
  Without the input, the thread is as today: the task page and workflow chats don't pass it.
- `RoundSections` (`components/chats/RoundSections.tsx`), for a chat whose `mode` is `freestyle`:
  - the followed version is the newest mockup with `from_question` false;
  - if there is none, no panel is drawn (decision 9);
  - if its `mockup.shown` row is among the loaded thread items, the version is passed to `ActivityThread` and the top "Mockups" section is not drawn;
  - otherwise the top section is drawn with `feedback={false}` (decision 8).
- `lib/types.ts` (`MockupInfo.from_question`) and the generated `lib/api-types.ts` (`npm run gen:api`).

## Data and interfaces

- **MCP**: `show_mockup(key, html, title)` is allowed for a `freestyle` run. Same answer (`{version}`), same errors (`too_large`, `invalid_mockup`, `too_many_mockups`, `run_not_running`). No new tool.
- **REST**: `GET /api/tasks/{key}/mockups` items gain `from_question: bool`. Additive; no migration.
- **Methodology text `freestyle`**, Tools section. The `ask_human` line becomes `ask_human(key, question, choices?, mockup_html?, mockup_title?, mockup_choices?, form?)`. A new line: `show_mockup(key, html, title)`: show a screen or a flow as a mockup in the chat, then keep working. And the paragraph:

  > **Mockups.** Show a mockup only when the person asks for one ("show me a mockup", "draw how it would look"), or when a screen or a flow is clearly easier to show than to describe. Never show one unprompted for other kinds of work. A mockup is one self-contained HTML document (inline CSS and JS only, at most 2 MB) shown in a sandboxed frame: it cannot call the network or read cookies. Make it follow the project's own look, and keep it as small as shows the point. Each one becomes the chat's next version (v1, v2, …), at most 50 in a chat. `show_mockup` shows a version and lets you keep working: say in your reply what it shows and ask what to change, then show the next version. To let the person choose between options, ask with `ask_human` and `mockup_html`, `mockup_title` and `mockup_choices`: put `data-megoo-choice="<id>"` on each clickable option and list every such id in `mockup_choices` (at most 12). A click only preselects; the person still sends the answer. Still reply in text.

## Error handling and edge cases

- **The 51st mockup**: `too_many_mockups`, for both tools, as today. The agent says so in its reply.
- **A turn that ended mid-call**: `run_not_running`, as for every tool that changes state.
- **Only question mockups in the chat**: no panel; each is in its question card.
- **The newest shown mockup's row is outside the 200 loaded items**: the top section, without Feedback.
- **A question mockup newer than the newest shown mockup**: the panel stays on the shown one; its count reads "v2 of 3" and v3 is a click away, view-only.
- **A read-only viewer or an ended chat**: the panel is view-only in a chat anyway. Question cards keep their own rules.
- **The mockups list fails to load**: the panel shows its error where it sits, as today; the row's line still shows.
- **A workflow chat or the task page**: nothing changes, including Feedback and Approve.
- **An install whose freestyle text was customised**: the tool is allowed, but the text doesn't mention it until an admin adds the paragraph.

## Testing

**Backend** (run with `megoocolab-runner services run test -- uv run pytest <paths> -q`)

- `tests/workflow/test_mockups.py`:
  - a freestyle run of a freestyle chat calls `show_mockup` twice: versions 1 and 2 are stored, the run is still running, no question exists, and two `mockup.shown` events are recorded. Its workflow is in stage `build`, so this also shows the stage check doesn't apply;
  - with a submitted design row put on that task by hand, `show_mockup` still works (`_design_pending` can't block a chat);
  - `ask_human` with `mockup_html` and `mockup_choices` from a freestyle run stores the version with its choices and links it to the question; answering with a mockup choice id is accepted and queues the next freestyle turn;
  - with 49 mockups already stored, a freestyle run's next one is the 50th and the one after is refused with `too_many_mockups`, for both tools;
  - the existing role loop skips `freestyle` as it skips `brainstorm`: every other role is still refused.
- `tests/mcp/test_workflow_tools.py`: `ALLOWED["show_mockup"]` is `{"brainstorm", "freestyle"}`.
- `tests/workflow/test_freestyle_setup.py`: `show_mockup` moves to the tools freestyle may use.
- `tests/workflow/test_methodology.py`: a new test that the freestyle text lists `show_mockup(key, html, title)`, has `**Mockups.**`, `mockup_choices` and `data-megoo-choice`. The history test passes once the hash is appended.
- The mockups list: `from_question` is true for a question mockup and false for a shown one.

**Frontend** (Vitest, `tsc`, `eslint`)

- `MockupPanel.test.tsx`: `feedback={false}` draws no Feedback box; `follow` opens on that version; `picked` and `onPick` are honoured; with none of them, today's tests pass unchanged.
- `ActivityThread.test.tsx`: with the version given, that row draws the panel and an older row has "View", which switches the panel's version; without it, the rows are as today.
- `RoundSections.test.tsx`: a freestyle chat with shown mockups has no "Mockups" heading, has the panel in the Activity region, and switches versions; a workflow chat still has the "Mockups" section; a freestyle chat whose row isn't loaded draws the top section without Feedback; one with only question mockups draws no panel.

**Playwright**: a new `frontend/e2e/chat-mockups.spec.ts`, built like `cards.spec.ts`. In a freestyle chat the fake agent answers "Show me a mockup" with `show_mockup` (v1) and a reply, and the next message with `show_mockup` (v2) and `ask_human` with a question mockup (v3). The test checks: the v1 frame appears in the thread; then the panel is on v2's row and v1's row has "View"; "View" shows v1; a click in the question's frame preselects and "Send answer" sends. The README's end-to-end section gets its paragraph.

## Risks

- **Token use grows with each mockup.** The HTML of every version stays in the resumed freestyle session. It would show as higher token counts on turns after mockups. The text asks for small mockups; nothing enforces it below 2 MB.
- **A fresh session can't see its earlier mockups.** After a lost session, or with an agent program that can't resume, the agent has the conversation's words but not the HTML it showed, so "make the button blue" becomes a redraw from the words. It would show as a v3 that differs from v2 in more than what was asked.
- **The panel moving between rows could fight the chat's follow-the-bottom scrolling.** The frame has a fixed height, so the row doesn't grow after it loads. The Playwright test would show a jump.
- **The thread now holds client state** (the picked version). A regression would show as "View" doing nothing, which the Vitest test covers.

## Deferred

- **Reading a mockup back** (a `get_mockup` tool, or the mockups a turn showed in "Conversation so far"). Reopen when people report that iterating breaks after a lost session, or when an agent program that can't resume is used for chats.
- **The panel in the thread for workflow chats and the task page.** Reopen if people ask for it there; it needs a place for Feedback and Approve.
- **A link from the thread line to the panel on the task page.** Reopen with the item above.

## Out of scope

- Any change to brainstorm, design revision, the task page or workflow chats.
- The mockup limits, the sandbox and the CSP.
- A subagent that draws the mockup for a freestyle turn.
- Mockups in cron runs or Knowledge Base drafts.
