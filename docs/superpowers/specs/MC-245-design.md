# MC-245 design: sharper brainstorm questions and designs

## Goal

A brainstorm's questions say how much attention each one deserves and rate their options honestly, and its design separates the few decisions that matter from the routine ones. Mockups come after the questions that shape a screen, and a subagent draws the one that gets redrawn. Only the two methodology texts, the tests that pin them, the hash history and `NOTICE` change.

## Terms

- **Level**: how much of the person's attention a question deserves: Skim, Check, Decide carefully or Your call. Avoid: priority, severity.
- **Axis**: one of the four things every option is rated on: user experience, correctness, risk, recurring cost. Avoid: criterion, dimension.
- **Rating**: good, mixed or poor on one axis. Avoid: score, grade.
- **Locked decision**: a decision that is hard to reverse, surprising without context, and a real trade-off (all three). Avoid: durable, key decision.
- **Routine choice**: every other decision. Avoid: minor decision.
- **Preview mockup**: the mockup of the decided screen, sent with `show_mockup` after the questions that shape it are answered, and redrawn after feedback. Avoid: draft, prototype.
- **Visual question**: a question whose options can't be judged in words, asked with a click-to-pick mockup of those options. Avoid: mockup question, layout question.
- **Brief**: what the brainstorm writes for the subagent that draws a preview mockup. Avoid: prompt, spec.
- **The texts**: `brainstorm.md` and `design_revision.md` in `backend/app/workflow/methodology_texts/defaults/`.

## Decisions

### Locked decisions

Both depart from the task as written, both trade real things, and once the default ships, every install that has not customised the text runs it.

**1. When a brainstorm may show a mockup: questions first.** The agent asks the questions that shape a screen in words, then shows one preview mockup of what was decided. A visual question may still carry a click-to-pick mockup, because there the mockup is the question. This replaces the task's "undecided parts are drawn from the recommendations": a preview mockup now has few undecided parts, and whatever the person did not decide is still labelled "assumed".

| Option | User experience | Correctness | Risk | Recurring cost |
| --- | --- | --- | --- | --- |
| **Questions first; a mockup on a question only when options must be seen** | good | good | good | mixed |
| Only at the end, none on questions | mixed | good | good | good |
| Any time, undecided parts labelled "assumed" (the task as written) | mixed | mixed | mixed | poor |

Its weakest axis is recurring cost: a later answer can outdate the mockup of a visual question, so the preview mockup is one more draw. "Only at the end" lost because layout choices would be judged from descriptions alone. "Any time" lost because people react to a screen that later answers change, and each change is a redraw. The human's words: a mockup before the brainstorming makes no sense, because the brainstorming may change how the screen looks.

**2. Which mockups a subagent draws, and who sends them: the subagent draws and sends the preview mockup; the brainstorm draws visual questions.**

| Option | User experience | Correctness | Risk | Recurring cost |
| --- | --- | --- | --- | --- |
| **Subagent calls `show_mockup` for the preview mockup; the brainstorm draws visual questions** | good | good | good | mixed |
| Subagent draws every mockup with `show_mockup`; picking is by choices | mixed | good | good | good |
| Subagent also sends the visual question with `ask_human` | good | mixed | mixed | good |
| Subagent returns the HTML; the brainstorm sends it | good | good | good | poor |

Its weakest axis is recurring cost: the markup of a visual question still lands in the brainstorm's context, once per such question, so the text asks for small sketches of the options there. "Every mockup with `show_mockup`" lost because nobody could click inside a mockup any more. "Subagent sends the question" lost because the question, its level and its ratings would pass through a second agent that may alter them or fail validation. "Returns the HTML" lost because the markup would enter the brainstorm's context twice (the result and the tool call), which is worse than drawing it there.

### Routine choices

- "Decisions" stays as the design's heading, with "Locked decisions" and "Routine choices" as its two parts; a design with no locked decision keeps a plain Decisions list (the human's pick).
- Section order: Goal, Terms, Decisions, Verified facts, Architecture, Data and interfaces, Error handling and edge cases, Testing, Risks, Deferred, Open threads, Out of scope. "Drop any that do not apply" and "scale it to the task" stay.
- The level is the question's first line: `**Decide carefully** — high stakes, close call: <one-line reason>`. A form carries one level for the whole form. Levels stay out of the design.
- Each choice's `description` says what the choice is, then ends with its ratings as plain text: `UX good · correctness mixed · risk good · cost good`. An axis that does not apply is left out (a dash in a ratings table).
- The recommendation's why is the last paragraph of the question body, not the choice's description, because a description holds 300 plain-text characters and the body is Markdown.
- A Your call question has no ratings. Its body says "My lean: …" with a one-line reason, and the lean is still marked `recommended` so the person can accept it with one click.
- `design_revision.md` gets the template in full and a short version of the question and mockup rules, because a revision can run in a fresh session that never saw the brainstorm text.
- A revision keeps the sections of the design it revises: a design written before this change is not restructured for its own sake.
- `NOTICE` credits grill-with-ui next to superpowers, as it already does for the texts' other source.
- Step 8 of `design_revision.md` shows `submit_design(key, markdown, follow_ups?)` instead of `submit_design(key, markdown)`, so the call matches step 5. One phrase, in a file this task re-versions anyway; strike it if you'd rather keep the task narrow.

## Verified facts

- A choice's `label` holds at most 80 characters and its `description` 300; a question's body holds 4,000 (`backend/app/workflow/questions.py`, `MAX_LABEL`, `MAX_DESCRIPTION`, `MAX_BODY`). Longer is refused with `too_large`.
- The question card draws the body as Markdown and a choice's description as plain text (`frontend/src/components/workflow/QuestionCard.tsx`). A design is drawn as Markdown with GFM, so ratings tables render (`DocumentView.tsx`, `ui/Markdown.tsx`).
- A mockup reaches people only as the `html` argument of `show_mockup` or `ask_human`. `show_mockup` returns `{"version": n}`. No tool reads a mockup's HTML back (`backend/app/mcp_server/workflow_tools.py`).
- Click-to-pick works only on a mockup sent with `ask_human`. A clicked id that is also a `choices` id resolves to that choice (`questions._choice_label`), so a visual question can use the same ids in both.
- A read-only Claude Code session has no Write or Edit tool, and MegooColab's whole MCP server is pre-approved, with each call scoped by the run's token (`runner/internal/adapters/adapters.go`, `SessionMeta`). A subagent can run in such a session: this brainstorm used one.
- The defaults are versioned. `DEFAULT_HISTORY` in `methodology_history.py` lists each key's hashes, `test_default_history_ends_with_the_current_texts` fails until the new hash is appended, and at startup `methodology.upgrade_defaults` gives the new text to every install whose current version is still an older default. Customised texts are never touched.
- A design revision runs with `design_revision.md` only (`engine.py`, `key_override`), in the brainstorm's session when it can be resumed and in a fresh one otherwise.
- The methodology text counts against the 60,000-character prompt and is never trimmed; the thread, then the task description, are cut to make room (`context.py`, `MAX_PROMPT_CHARS`). Today `brainstorm.md` has 8,836 characters and `design_revision.md` 4,619.
- Tests that already pin these texts and must keep passing: `test_every_default_mentions_its_tools`, `test_every_text_that_lists_ask_human_teaches_forms`, `test_defaults_teach_the_disciplines` and `test_reviewers_cannot_ask_human_everyone_else_can` in `backend/tests/workflow/test_methodology.py`.
- Nothing in the code reads a design's headings. `plan.md` receives the approved design as a whole.
- `NOTICE` says the default texts are adapted from superpowers and carries the MIT text. grill-with-ui's `LICENSE` is MIT.

## Architecture

No code changes. Four files change, plus one test file.

**`brainstorm.md`**

- *Process, step 1 (explore).* Add: note each fact you establish while exploring, with the file it came from. Say it in a question it bears on, and list it in the design's "Verified facts".
- *Process, step 3 (questions) and step 4 (approaches)* point to a new section, **"How to ask a question"**, placed after Process:
  - **Level.** The first line names one level and a one-line reason. Skim: low stakes. Check: high stakes, clear answer. Decide carefully: high stakes, close call. Your call: taste or naming. Stakes are how costly a wrong pick is; closeness is how near the options are.
  - **Rated options.** Every choice's description rates it good, mixed or poor on UX (how it feels to the person using the result), correctness (works as intended, fits the system, no burden to maintain), risk (what can go wrong and how badly, including lock-in) and cost (the recurring bill: money, tokens, latency; never build effort). The text states the 300-character limit.
  - **An honest recommendation.** The body ends with the why. It names the recommended choice's weakest axis and what it gives up there; for risk it says whether that means "could break" or "hard to undo". When the choice is best or tied on every axis, say so plainly and don't invent a weakness; such a question is never Decide carefully.
  - **Your call.** No ratings; "My lean" and a reason.
  - **Terms.** Keep a running vocabulary as it settles: the term, a one-sentence definition, the words to avoid. Define a term in the first question that uses it, and use the terms the same way in later questions and in the design.
- *Process, step 5 and the Mockups section.*
  - **When.** Ask the questions that shape a screen first, in words. Then show a preview mockup with `show_mockup` and ask what should change. A visual question is the one exception.
  - **Visual question.** `ask_human` with `mockup_html`, drawn by the brainstorm itself: small sketches of the options, each clickable, with the same ids listed as rated `choices`.
  - **Preview mockup by a subagent.** When the agent has a subagent tool, it writes a brief and waits for the subagent in the foreground, one draw at a time. The brief says: which screen and where it lands in the product (for a change to an existing app, the page and the files that show its look); what was decided; what is assumed; for a redraw, only what changes; the mockup's rules (one self-contained HTML document, inline CSS and JS, at most 2 MB, no network); that the session is read-only; and to call `show_mockup(key, html, title)` itself and reply with one line, the version number and what the mockup shows, never the HTML. For a redraw the brainstorm continues the same subagent when its tool allows, so the subagent still has its markup; otherwise the brief describes the whole screen again.
  - **Fallback.** With no subagent tool, or when the subagent fails or replies without a version number, the brainstorm draws the mockup itself, as today.
  - **Assumed.** Anything in a mockup that the person did not decide is drawn from the agent's recommendation and carries a visible "assumed" label.
  - **Reopen, never override.** Feedback on a mockup that contradicts an answered question reopens that question with a new `ask_human` that quotes the feedback. The answer changes only when the person answers again.
- *What a design contains.* The new template (see "Data and interfaces"), with the three tests of a locked decision.
- *Hard rules.* One line added: never change an answered question on your own.

**`design_revision.md`**

- A "What a design contains" section with the same template and the locked decision tests.
- Process step 3 gains a short form of the question rules (level line, rated choices, weakest axis, My lean); step 6 and the mockup hard rule gain the subagent draw, the "assumed" label and the reopen rule.
- Step 4 keeps "keep the same section structure" and adds that an older design is not restructured.
- Step 8's call shows `follow_ups?`.

**`methodology_history.py`**: the new hash appended to `brainstorm` and to `design_revision`.

**`NOTICE`**: one paragraph saying the brainstorm and design revision texts adapt ideas from grill-with-ui (https://github.com/jasonku09/grill-with-ui, MIT), with its copyright line taken from that repository's `LICENSE`.

## Data and interfaces

The design template, as both texts will list it:

- **Goal**: what changes for the user, in one or two sentences.
- **Terms**: each term, a one-sentence definition, and the words to avoid.
- **Decisions**
  - **Locked decisions**: for each, the decision, a ratings table (options as rows, axes as columns, ratings as words, the chosen option in bold), the chosen option's weakest axis, and each rejected option with why it lost.
  - **Routine choices**: one line each, including the answers the human gave.
- **Verified facts**: what was found in the code, not asked, with the file.
- **Architecture**, **Data and interfaces**, **Error handling and edge cases**, **Testing**: as today.
- **Risks**: what can still go wrong, and what would show it.
- **Deferred**: what was put off, each with what would reopen it.
- **Open threads**: points raised that ended without a decision.
- **Out of scope**: as today.

How a question looks:

```
**Decide carefully** — high stakes, close call: <one-line reason>

<the question, what hangs on it, and any fact found in the code>

**Recommended: <label>.** Its weakest axis is <axis>: <what it gives up there>.
```

and a choice's description: `<what the choice is>. UX good · correctness mixed · risk good · cost good`

No model, endpoint, tool or config changes.

## Error handling and edge cases

- **A description over 300 characters** is refused with `too_large`. The text states the limit and tells the agent to shorten the sentence, never the ratings.
- **A question with no choices** still starts with its level and gives the recommendation in the body.
- **A form** carries one level; its inputs are not rated.
- **A design with no locked decision** has a plain Decisions list and no table. The agent does not promote a routine choice to fill the section.
- **An axis that does not apply** is left out of a description and shown as a dash in a table. Ratings are never invented.
- **The subagent cannot call `show_mockup`, fails, or returns HTML instead of a version number**: the brainstorm draws the mockup itself.
- **`show_mockup` after the design is submitted** is still refused with `design_submitted`; the texts keep that rule.
- **An install that customised either text** keeps its own text; an admin merges the new rules by hand in the methodology editor.

## Testing

- A new test in `backend/tests/workflow/test_methodology.py`, written first and seen failing, reads the two default files and checks:
  - `brainstorm.md` has the four level names, "My lean", "weakest axis", the four axis words, "never build effort", "300", "preview mockup", "visual question", "subagent", "assumed", and the reopen rule;
  - both texts have every template section name (Terms, Locked decisions, Routine choices, Verified facts, Risks, Deferred, Open threads, and the existing ones) and the three locked decision tests;
  - `design_revision.md` shows `submit_design(key, markdown, follow_ups?)` in its last step;
  - a size budget: `brainstorm.md` at most 15,000 characters and `design_revision.md` at most 8,500.
- `test_default_history_ends_with_the_current_texts` passes once both hashes are appended.
- Focused run: `megoocolab-runner services run test -- uv run pytest tests/workflow/test_methodology.py -q`. The full suite runs at the points the methodology already names.
- **Sample run, by hand**: after the change, start a brainstorm on a test task that has a screen. Its questions must show a level line, rated choices and a weakest-axis recommendation; no mockup may appear before the questions that shape the screen are answered; and its design must use the new sections. No automated test can show this, because the end-to-end tests use the fake agent.

## Risks

- **Longer texts leave less room for the thread.** The prompt holds 60,000 characters and the methodology is never trimmed. The size budget in the test keeps the growth to about 6,000 characters for the brainstorm. A sign of trouble: "older thread items omitted" on ordinary tasks.
- **Longer designs.** Ratings tables and seven more sections make designs longer, and the plan prompt inlines the design. "Drop any that do not apply" and "scale it to the task" stay to hold this back. A sign of trouble: small tasks with designs full of empty sections.
- **Ratings as decoration.** An agent may rate everything "good" or invent a weakness to look balanced. The weakest-axis rule and "don't invent weaknesses" push against both; only reading real questions shows whether it works.
- **Subagents of other agent programs.** Only Claude Code was checked. Where a subagent has no MegooColab tools, the fallback applies and nothing is lost but the saving.
- **A redrawn preview may drift.** When the same subagent cannot be continued, a new one redraws from the brief alone and the look may change between versions.

## Deferred

- **A tool that reads a mockup's HTML back**, so a new subagent can redraw from the last version. Reopen if redrawn previews drift.
- **A longer choice description.** Reopen if a sentence plus four ratings often does not fit in 300 characters.
- **Subagents drawing visual questions too.** Reopen if the markup of visual questions fills the brainstorm's context in practice.
- **Teaching `plan.md` the new sections** (locked decisions as binding, verified facts as not to be re-derived). Reopen if planners ignore them.

## Open threads

- The question format (level line first, ratings at the end of each description, the why as the body's last paragraph) was used in this brainstorm's own questions and drew no objection, but it was never confirmed in so many words.

## Out of scope

- More than one question per `ask_human` (the companion task: question rounds and Send-to-confirm).
- UI changes: rating chips, a level pill, Defer, Explore deeper, and structured `level` or `ratings` fields on `ask_human`.
- Any change to the other methodology texts, to limits in the code, or to the runner.
