# MC-245 implementation plan: sharper brainstorm questions and designs

## Goal
Rewrite the brainstorm and design revision methodology texts so that questions carry a level, rated choices and an honest weakest-axis recommendation; designs use the new template with locked decisions and routine choices; and mockups come after the questions that shape them, with a subagent drawing the preview mockup.

## Architecture
This changes text only. The new versions of `brainstorm.md` and `design_revision.md` ship as new defaults. Their SHA-256 hashes are appended to `DEFAULT_HISTORY` so that `methodology.upgrade_defaults` gives them to installs that have not customised these texts. New tests in `backend/tests/workflow/test_methodology.py` pin the phrases, the order of the template sections and a size budget. `NOTICE` credits grill-with-ui.

## Conventions for every step
- Work on the current branch `megoo/MC-245-brainstorm-text-importance-levels-rated`. Make one commit per step with the subject given in the step. The commit body says why and what in plain sentences and ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- Write the tests first and watch them fail, then change the text, then run the tests again.
- **Each text file changes in exactly one step**, so that exactly one new hash is appended per key. Never append an intermediate hash. If you have to edit the text again inside the same step, replace the hash you appended in that step; never add a second one.
- Hash: `sha256sum backend/app/workflow/methodology_texts/defaults/<key>.md`. Append the hex digest as the last entry of `DEFAULT_HISTORY["<key>"]` in `backend/app/workflow/methodology_history.py`. Keep the file's LF line endings and its single trailing newline.
- **Pinned phrases must not be split by a line wrap.** The texts wrap at about 115 to 120 characters. Never break a line inside a phrase that a test pins (for example `**Your call**`, `never build effort`, `` `submit_design(key, markdown, follow_ups?)` with the **complete** ``). Reflow the line instead.
- Focused test command, run from `backend/`: `megoocolab-runner services run test -- uv run pytest tests/workflow/test_methodology.py tests/kb/test_review_fixes.py tests/memory/test_context.py tests/mcp/test_kb_tools.py -q`. These are all the tests that read these texts. Lint: `uvx ruff check --select E9,F tests/workflow/test_methodology.py`. Never start two pytest runs at once.
- Keep every phrase that existing tests already pin: `ask_human`, `submit_design`, `follow_ups`, `<untrusted`, `show_mockup`, `design_submitted`, `form?`, `get_form_guide()`, `**Forms.**`, `kb_search`, `kb_read`, `search_memory`, `ask_memory`. Never add `docs/superpowers/specs`.

## File map
| File | Change |
| --- | --- |
| `backend/app/workflow/methodology_texts/defaults/brainstorm.md` | Explore step notes verified facts; a new "How to ask a question" section; the Mockups section rewritten (questions first, visual question, subagent-drawn preview, assumed, reopen); the new design template; one new hard rule (step 1) |
| `backend/app/workflow/methodology_texts/defaults/design_revision.md` | Short question rules in step 3; step 4 does not restructure older designs; mockup rules in step 6 and the hard rule; a "What a design contains" section; step 8 shows `follow_ups?` (step 2) |
| `backend/app/workflow/methodology_history.py` | One new hash for `brainstorm` (step 1) and one for `design_revision` (step 2) |
| `backend/tests/workflow/test_methodology.py` | New constants `DESIGN_SECTIONS` and `LOCKED_TESTS`, and three new tests (steps 1 and 2) |
| `NOTICE` | A grill-with-ui MIT paragraph (step 3) |

## Steps

### 1. Brainstorm text: levels, rated choices, terms, preview mockups and the new design template
**Tests first.** Add the constants and two tests from Appendix C to the end of `backend/tests/workflow/test_methodology.py`: `DESIGN_SECTIONS`, `LOCKED_TESTS`, `test_brainstorm_text_rates_questions_and_shows_screens_after_their_questions`, and `test_design_texts_teach_the_design_template`, with `keys = ("brainstorm",)` for now. Run the focused command. Both tests should fail on their first missing phrase (for example `## How to ask a question`, or `## What a design contains` has no `**Terms**`).

**Text.** Edit `brainstorm.md` exactly as Appendix A says (A1 to A6). The sections you do not touch stay word for word.

**Hash.** Append the new hash to `DEFAULT_HISTORY["brainstorm"]`.

**Check.** Run the focused command and the lint, and confirm that everything passes. That includes `test_default_history_ends_with_the_current_texts`, `test_every_default_mentions_its_tools`, `test_every_text_that_lists_ask_human_teaches_forms` (still 10 keys), `test_defaults_teach_the_disciplines`, `test_reviewers_cannot_ask_human_everyone_else_can`, and `test_kb_section_is_left_out_before_the_description_is_cut`. Also check `wc -c` on the file: it must be at most 15,000 characters, and about 13,500 is expected.

Commit: `docs(methodology): brainstorm questions carry levels and ratings, designs separate locked decisions (MC-245)`

### 2. Design revision text: the same template, short question and mockup rules, `follow_ups?` in step 8
**Tests first.** Add `test_design_revision_text_keeps_the_brainstorm_rules` from Appendix C, and change `keys` in `test_design_texts_teach_the_design_template` to `("brainstorm", "design_revision")`. Run the focused command. Both tests should fail on `design_revision`.

**Text.** Edit `design_revision.md` exactly as Appendix B says (B1 to B5).

**Hash.** Append the new hash to `DEFAULT_HISTORY["design_revision"]`.

**Check.** Run the focused command and the lint, and confirm that everything passes. Check `wc -c`: at most 8,500 characters, and about 7,700 is expected.

Commit: `docs(methodology): design revision follows the new design template and question rules (MC-245)`

### 3. NOTICE: credit grill-with-ui
This step changes no code, so it has no test. In `NOTICE`, after the superpowers MIT block (at the end of its last paragraph, "...IN THE SOFTWARE."), add one blank line and then the paragraph and licence block from Appendix D. Check it with `grep -n 'grill-with-ui' NOTICE` and `git diff NOTICE`: only the new lines should show. This is the last build step, so Build runs the full suite here.

Commit: `docs(notice): credit grill-with-ui for the brainstorm and design revision texts (MC-245)`

## Final verification
- Full backend suite, in its parallel form, from `backend/`: `megoocolab-runner services run test -- uv run pytest -q -n auto`. Known flaky tests (dashboard timing, the 7 agent_running cleanup tests) are not regressions.
- `wc -c backend/app/workflow/methodology_texts/defaults/brainstorm.md backend/app/workflow/methodology_texts/defaults/design_revision.md` shows at most 15,000 and 8,500 characters.
- **Sample run, by hand** (after merge and a restart, which upgrades the uncustomised defaults): start a brainstorm on a test task that has a screen. Its questions must show a level line, rated choices and a weakest-axis recommendation (or "My lean" for Your call). No mockup may appear before the questions that shape the screen are answered, except a visual question. Its design must use Terms, Decisions with Locked decisions and Routine choices, Verified facts, Risks, Deferred and Open threads where they apply. No automated test can show this, because the end-to-end tests use the fake agent.

---

## Appendix A: `brainstorm.md` edits

**A1. Process step 1.** At the end of the step, after "Do not ask a human what the repository can tell you.", add:
> Note each fact you establish this way, with the file it came from: say it in the question it bears on, and list it in the design's "Verified facts".

**A2. Process steps 3, 4 and 5.**
- Step 3: after "Focus on purpose, constraints, who uses it, success criteria and what is out of scope.", add: `Write every question as "How to ask a question" below says.`
- Step 4 becomes: `**Propose 2 or 3 approaches** with trade-offs and your recommendation. Present them as a question with rated choices (see "How to ask a question") so the human can pick.`
- Step 5 becomes: `**Show a screen once its questions are answered.** For a UI layout, a flow or an architecture picture, ask the questions that shape it in words first, then show a preview mockup of what was decided (see "Mockups" below). Do not use a mockup for a purely conceptual question.`
- Step 6 stays as it is.

**A3. A new section `## How to ask a question`**, placed between `## Process` and `## Mockups`:

```
## How to ask a question

**Level.** The question's first line names one level and a one-line reason, for example
`**Decide carefully** — high stakes, close call: <reason>`. Stakes are how costly a wrong pick is; closeness is how
near the options are.

- **Skim**: low stakes.
- **Check**: high stakes, clear answer.
- **Decide carefully**: high stakes, close call.
- **Your call**: taste or naming.

A form carries one level for the whole form, and its inputs are not rated. A question without choices still starts
with its level and gives the recommendation in its body.

**Rated options.** Each choice's `description` says what the choice is, then ends with its ratings, good, mixed or
poor on four axes: `UX good · correctness mixed · risk good · cost good`.

- **UX**: how it feels to the person using the result.
- **Correctness**: works as intended, fits the system, no burden to maintain.
- **Risk**: what can go wrong and how badly, including lock-in.
- **Cost**: the recurring bill (money, tokens, latency), never build effort.

Leave out an axis that does not apply; never invent a rating. A description holds at most 300 characters (longer is
refused with `too_large`): shorten the sentence, never the ratings.

**An honest recommendation.** Mark one choice `recommended` and end the body with why:
`**Recommended: <label>.** Its weakest axis is <axis>: <what it gives up there>.` For risk, say whether the weakness
means "could break" or "hard to undo". When the choice is best or tied on every axis, say so plainly and don't
invent a weakness; such a question is never Decide carefully.

**Your call.** No ratings. The body ends with "My lean: <label>" and a one-line reason, and the lean is still marked
`recommended` so the person can accept it with one click.

**Terms.** Keep a running vocabulary as it settles: each term, a one-sentence definition, and the words to avoid.
Define a term in the first question that uses it, and use the terms the same way in later questions and in the
design.
```

**A4. Replace the `## Mockups` section**, from its first paragraph up to the paragraph that begins "**The design is approved together with its mockup.**" (exclusive). Keep that paragraph and everything after it unchanged.

```
## Mockups

A mockup is one self-contained HTML document (inline CSS and JS only, at most 2 MB) shown in a sandboxed frame. It
cannot call the network or read cookies. Every mockup becomes the task's next version (v1, v2, …), and people
looking at the task see a new version appear by itself.

**Questions first.** Ask the questions that shape a screen in words. Then show a **preview mockup** of what was
decided with `show_mockup(key, html, title)`, which shows a version and lets you keep working, and `ask_human` what
should change. When the answer comes, show the next version. Repeat until the human is happy.

**Visual question.** The one exception: a question whose options can't be judged in words (two layouts, for
example) carries a click-to-pick mockup of them (`ask_human` with `mockup_html`, `mockup_title`, `mockup_choices`).
Draw it yourself, as small sketches of the options, not full screens. Put `data-megoo-choice="<id>"` on each
clickable element, for example `<button data-megoo-choice="layout-a">Layout A</button>`, and list every such id in
`mockup_choices` (at most 12). A click on an id you did not list is ignored. Use the same ids as the question's
rated `choices`: clicking is a second way to pick. Only question mockups have clickable choices.

**A subagent draws the preview mockup.** When you have a subagent tool, write a brief and wait for the subagent in
the foreground, one draw at a time, so the markup stays out of your context. The brief says:

- which screen, and where it lands in the product (for a change to an existing app, the page and the files that
  show its look);
- what was decided, and what is assumed;
- for a redraw, only what changes;
- the mockup rules above, and that the session is read-only;
- to call `show_mockup(key, html, title)` itself and reply with one line, the version number and what the mockup
  shows, never the HTML.

For a redraw, continue the same subagent when your tool allows, so it still has its markup; otherwise the brief
describes the whole screen again. With no subagent tool, or when the subagent fails or replies without a version
number, draw the mockup yourself.

**Assumed.** Anything in a mockup that the person did not decide is drawn from your recommendation and carries a
visible "assumed" label.

**Reopen, never override.** Feedback on a mockup that contradicts an answered question reopens that question: ask it
again with a new `ask_human` that quotes the feedback. The answer changes only when the person answers again.
```

**A5. Replace the bullet list and the sentence before it in `## What a design contains`.** The closing paragraph "Design for isolation: ... YAGNI ..." stays as it is.

```
Write the markdown for `submit_design` with these sections, in this order, dropping any that do not apply:

- **Goal**: what changes for the user, in one or two sentences.
- **Terms**: each term, a one-sentence definition, and the words to avoid.
- **Decisions**, in two parts:
  - **Locked decisions**: for each, the decision, a ratings table (options as rows, the four axes as columns,
    ratings as words, a dash for an axis that does not apply, the chosen option in bold), the chosen option's
    weakest axis, and each rejected option with why it lost.
  - **Routine choices**: one line each, including the answers the human gave.

  A decision is locked when it passes all three tests: hard to reverse, surprising without context, and a real
  trade-off. Every other decision is routine. A design with no locked decision keeps a plain Decisions list; never
  promote a routine choice to fill the section.
- **Verified facts**: what you found in the code, not asked, with the file.
- **Architecture**: the pieces, how they connect, and which existing files and modules they touch.
- **Data and interfaces**: new or changed models, endpoints, messages, config.
- **Error handling and edge cases**.
- **Testing**: what will be tested and how.
- **Risks**: what can still go wrong, and what would show it.
- **Deferred**: what was put off, each with what would reopen it.
- **Open threads**: points raised that ended without a decision.
- **Out of scope**.

Levels belong to questions and stay out of the design.
```

**A6. Hard rules.** After "- Never invent answers for the human. If a decision is theirs, ask.", add:
`- Never change an answered question on your own. When something contradicts an answer, ask again.`

## Appendix B: `design_revision.md` edits

**B1. Process step 3.** Keep its current sentences and add this as a continuation of the same list item, indented three spaces:
```
   Write each question as the brainstorm does. Its first line names one level and a one-line reason: **Skim** (low
   stakes), **Check** (high stakes, clear answer), **Decide carefully** (high stakes, close call) or **Your call**
   (taste or naming). Each choice's `description` (at most 300 characters) says what the choice is and ends with its
   ratings, `UX good · correctness mixed · risk good · cost good`: good, mixed or poor, where cost is the recurring
   bill (money, tokens, latency) and never build effort. Leave out an axis that does not apply. The body ends with
   `**Recommended: <label>.**` and its weakest axis, or says plainly that it is best on every axis; don't invent a
   weakness. A Your call question has no ratings and ends with "My lean: <label>" and a reason. Use the design's
   Terms the same way.
```

**B2. Process step 4.** After "...keep the same section structure.", add: `A design written before the current template (see "What a design contains") is not restructured for its own sake: add a section only when the feedback needs it.` The rest of step 4 stays.

**B3. Process step 6.** At the end of the item, add:
```
   Draw it as the brainstorm does: when you have a subagent tool, write a brief and let a subagent draw the preview
   mockup and call `show_mockup` itself, replying with the version number, never the HTML; without one, or when it
   fails, draw it yourself. Anything the person did not decide carries a visible "assumed" label. Feedback that
   contradicts an answered question reopens it: ask it again with `ask_human`, quoting the feedback, instead of
   overriding the answer.
```

**B4. Process step 8** becomes: ``8. Call `submit_design(key, markdown, follow_ups?)` with the **complete** revised document, not a diff and not only the changed sections. Begin it with a short "Revision notes" paragraph that says what changed and why.`` Keep this on lines that do not split the pinned phrase `` `submit_design(key, markdown, follow_ups?)` with the **complete** ``.

**B5. A new section `## What a design contains`** between `## Process` and `## Hard rules`. It holds the same text as A5, word for word, including the "Levels belong to questions..." line, followed by a short intro line placed first: `A revised design uses the brainstorm's template:`. In the Hard rules, the mockup bullet becomes:
```
- Mockups work as in the brainstorm: ask the questions that shape a screen first, then show a preview mockup. A
  visual question (options that can't be judged in words) carries a click-to-pick mockup: clickable elements carry
  `data-megoo-choice="<id>"` and every id is listed in `mockup_choices` (at most 12). Make the design text match the
  mockup you show last.
```

## Appendix C: tests (append to `backend/tests/workflow/test_methodology.py`)

```python
DESIGN_SECTIONS = ("**Goal**", "**Terms**", "**Decisions**", "**Locked decisions**", "**Routine choices**",
                   "**Verified facts**", "**Architecture**", "**Data and interfaces**",
                   "**Error handling and edge cases**", "**Testing**", "**Risks**", "**Deferred**", "**Open threads**",
                   "**Out of scope**")
LOCKED_TESTS = ("hard to reverse", "surprising without context", "real trade-off")


def test_brainstorm_text_rates_questions_and_shows_screens_after_their_questions():
    """A brainstorm question names its level, rates its choices and names the recommendation's weakest axis; a
    preview mockup comes after the questions that shape the screen, drawn by a subagent when there is one (MC-245)."""
    body = (methodology.DEFAULTS_DIR / "brainstorm.md").read_text(encoding="utf-8")
    for phrase in ("## How to ask a question", "**Skim**", "**Check**", "**Decide carefully**", "**Your call**",
                   "My lean", "weakest axis", "UX", "correctness", "risk", "cost", "never build effort", "300",
                   "don't invent a weakness", "**Terms.**", "Verified facts", "preview mockup", "**Visual question.**",
                   "subagent", "never the HTML", "assumed", "Reopen, never override",
                   "Never change an answered question on your own"):
        assert phrase in body, phrase
    assert "Show visuals when words are not enough" not in body
    assert len(body) <= 15_000


def test_design_texts_teach_the_design_template():
    """Both design texts list the same sections, in order, and the three tests of a locked decision (MC-245)."""
    keys = ("brainstorm",)  # step 2 adds "design_revision"
    for key in keys:
        body = (methodology.DEFAULTS_DIR / f"{key}.md").read_text(encoding="utf-8")
        assert "## What a design contains" in body, key
        section = body.split("## What a design contains", 1)[1].split("\n## ", 1)[0]
        positions = [section.find(name) for name in DESIGN_SECTIONS]
        assert -1 not in positions, (key, [n for n, p in zip(DESIGN_SECTIONS, positions) if p == -1])
        assert positions == sorted(positions), key
        for phrase in LOCKED_TESTS:
            assert phrase in section, (key, phrase)
```

Added in step 2:

```python
def test_design_revision_text_keeps_the_brainstorm_rules():
    """A revision, which may run in a fresh session, asks and draws as the brainstorm does, keeps an older design's
    sections, and passes its follow-up tasks again (MC-245)."""
    body = (methodology.DEFAULTS_DIR / "design_revision.md").read_text(encoding="utf-8")
    for phrase in ("**Skim**", "**Check**", "**Decide carefully**", "**Your call**", "My lean", "weakest axis", "300",
                   "never build effort", "don't invent a", "preview mockup", "visual question", "subagent",
                   "never the HTML", "assumed", "reopens it", "is not restructured",
                   "`submit_design(key, markdown, follow_ups?)` with the **complete**"):
        assert phrase in body, phrase
    assert "Call `submit_design(key, markdown)`" not in body
    assert len(body) <= 8_500
```

In B1, "don't invent a\n weakness" may wrap, so the test pins only "don't invent a". Keep "don't invent a" on one line.

## Appendix D: `NOTICE` addition

```
The brainstorm and design revision texts (brainstorm.md and design_revision.md in the same directory) also adapt
ideas from grill-with-ui (https://github.com/jasonku09/grill-with-ui), distributed under the MIT License:

MIT License

Copyright (c) 2026 Jason Ku

<the same MIT permission, notice and warranty paragraphs as in the superpowers block above, copied verbatim>
```
Copy the three MIT paragraphs ("Permission is hereby granted…", "The above copyright notice…", "THE SOFTWARE IS PROVIDED…") verbatim from the superpowers block that is already in `NOTICE`. The copyright line `Copyright (c) 2026 Jason Ku` was taken from grill-with-ui's `LICENSE` on 2026-12-03.
