# MC-236 — Build steps run focused tests; the full suite runs three times; tests run in parallel whenever the project can

**Goal:** a build step and a step fix run only focused tests; the full suite runs for the step 1 baseline, on the last build step and at the finish; every session that can change the repository is told to run tests in parallel whenever the project can.

**Architecture:** text changes plus one new prompt constant. `PARALLEL_NOTE` in `backend/app/workflow/context.py` is appended right after `FOREGROUND_NOTE` for every role that is not read-only (implement, step_fix, final_fix, finish, pr_fix, pr_review, freestyle), so it reaches the baseline, the last step, the finish and every fix round, even on instances with customised texts. Five default methodology texts change (`build_implement`, `build_step_fix`, `build_step_review`, `review_final`, `plan`), each with its new hash appended to `methodology_history.py` in the same commit. No engine, model, endpoint or tool changes.

## Conventions for every step

- Branch `megoo/MC-236-build-steps-rerun-the-full-test-suite-fo` (already checked out). One commit per step. Subject `type(area): what changed (MC-236)`; the body says why; it ends with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Never commit `.megoocolab/`.
- TDD: write the test, run it and watch it fail, change the code/text, run it again and watch it pass.
- Backend commands run from `backend/`. A single test file: `megoocolab-runner services run test -- uv run pytest <file> -q`. Before each commit, the step's focused check: `megoocolab-runner services run test -- uv run pytest tests/workflow tests/mcp -q -n auto`. Never run two pytest commands at the same time. Lint: `uvx ruff check --select E9,F <changed .py files>` (120-character lines).
- **Hash of a changed default text** (needed by `test_default_history_ends_with_the_current_texts`), from `backend/`:
  `uv run python -c "import hashlib, pathlib; print(hashlib.sha256(pathlib.Path('app/workflow/methodology_texts/defaults/<key>.md').read_text(encoding='utf-8').encode('utf-8')).hexdigest())"`
  Append the printed hash as the **last** entry of `DEFAULT_HISTORY["<key>"]` in `backend/app/workflow/methodology_history.py`. Compute it only after the text is final for that step.
- Keep every phrase that a test pins on **one line** of the text (never split it across a line wrap), otherwise `in` checks fail.
- Reviewer texts must keep avoiding the phrases `test_review_instructions_never_ask_the_reviewer_to_run_tests` (`tests/workflow/test_build.py`) forbids: "run tests", "running the tests", "Run them", "run the full", "Run the **full**", "suite is green". Reviewer texts say "the whole suite".
- Existing tests that must keep passing: `test_baseline_texts`, `test_defaults_teach_the_disciplines`, `test_default_history_ends_with_the_current_texts`, `test_every_text_that_lists_ask_human_teaches_forms` (all `tests/workflow/test_methodology.py`), the forbidden-phrases test in `tests/workflow/test_build.py`.

## File map

| File | Change |
| --- | --- |
| `backend/app/workflow/context.py` | New constant `PARALLEL_NOTE` after `FOREGROUND_NOTE`; `render()` appends it after `FOREGROUND_NOTE` for non-read-only roles. |
| `backend/tests/workflow/test_context.py` | New test for `PARALLEL_NOTE`; the library-docs test expects `DOCS_NOTE` after `PARALLEL_NOTE` for working roles. |
| `backend/app/workflow/methodology_texts/defaults/build_implement.md` | Focused tests per step; new "## Which tests to run"; last-step full suite; hard-rule exception; "let it finish". |
| `backend/app/workflow/methodology_texts/defaults/build_step_fix.md` | Process items 5 and 6: focused tests, last-step full suite; "let it finish". |
| `backend/app/workflow/methodology_texts/defaults/build_step_review.md` | Tests check accepts focused runs; last step needs a whole-suite run; parallel-only failures. |
| `backend/app/workflow/methodology_texts/defaults/review_final.md` | Tests check: focused step runs are expected; the last step's whole-suite run is the Build's evidence. |
| `backend/app/workflow/methodology_texts/defaults/plan.md` | Focused step commands, parallel form; parallel final verification. |
| `backend/app/workflow/methodology_history.py` | One new hash for each of the five texts. |
| `backend/tests/workflow/test_methodology.py` | Four new tests pinning the text rules. |
| `AGENTS.md` | "Checks" backend line: focused vs. parallel; never two pytest at once. |

## Text A — `PARALLEL_NOTE` (context.py)

Insert right after `FOREGROUND_NOTE` (before the `DOCS_NOTE` comment):

```python
# Most of an agent's time went to running tests, often serially (MC-236): sessions that run tests are told to use the
# test runner's own workers whenever the project can, also when the project documents no parallel command.
PARALLEL_NOTE = """## Parallel tests
Run tests in parallel whenever the project can: a full suite always, and a focused run that covers more than a few
test files.
- If the project documents a parallel command (AGENTS.md, the README, `megoocolab.toml`, the plan), use it.
- If it documents none, check whether its test runner can run in parallel as installed (for example `pytest -n auto`
  when `pytest-xdist` is a dependency; `go test` and Vitest already do; Jest's `--maxWorkers`) and use that.
  Never add a dependency for it.
- Parallel means the test runner's own workers, in one command. Never start two test commands at the same time.
- A test that fails in a parallel run: run it again on its own and record both runs. If it passes alone, it is not
  parallel-safe: say so in your summary. If many tests do this, run the suite serially for this task and say so.
- Run the full suites of one task the same way (the baseline, the last step, the finish), so they can be compared.
- If the project's tests can't run in parallel at all, say so in your summary, so a person can add it."""
```

In `build_prompt.render()`, replace
`parts.append(READ_ONLY_NOTE if role in READ_ONLY_ROLES else FOREGROUND_NOTE)` with:

```python
        if role in READ_ONLY_ROLES:
            parts.append(READ_ONLY_NOTE)
        else:
            parts.extend((FOREGROUND_NOTE, PARALLEL_NOTE))
```

## Text B — `build_implement.md`

1. "## Your job", item 4 becomes:

```
4. Run focused tests and lint while you work and before you commit (see "Which tests to run"), and record the runs
   you rely on with `record_tests` (see "Evidence before claims"). Do not run the full suite for a step: it runs
   only for the test baseline and on the last step.
```

2. New section, inserted between "## Your job" and "## When something fails":

```
## Which tests to run

A step runs **focused tests**: the step's own tests, the tests of the modules and areas the step touches, and the
project's lint and type checks. When the plan names the step's test command, run at least that. Run them as
"Parallel tests" says.

The full suite runs three times per task, and a step never runs it otherwise:

- **The test baseline**, before step 1 changes anything (see "The test baseline").
- **The last step**, the one whose heading in your prompt reads "Step N of N" (both numbers the same): after the
  step's work and its focused tests, and before the commit, run the full suite once, as "Parallel tests" says, and
  record it with `record_tests`.
- **The finish**, after the final review.

On the last step, a failing test that is not in the baseline is yours, whichever step caused it: fix it in this
step's commit and name it, and the step that caused it, in your summary. Without a baseline, a failure that the
task's changes can't explain goes to a person (see "When you are blocked"). On a one-step plan, step 1 is also the
last step: the baseline before any change, the full suite before the commit.
```

3. "## Evidence before claims", item 1 becomes:
`1. Run the command that proves it (the tests, the linter, the build), now, and let it finish.`

4. "## Hard rules", the second bullet becomes:

```
- Do not do work that belongs to other steps, even if you can see it is needed. Mention it in the summary. The one
  exception: on the last step, fix a failure of the full suite that is not in the baseline (see "Which tests to
  run").
```

"## The test baseline" stays unchanged.

## Text C — `build_step_fix.md`

1. Process item 5 becomes:

```
5. Stay inside the step. Do not start other steps, refactor unrelated code or expand scope. If the reviewer's
   finding needs a change outside the step, say so in the summary. The one exception is the last step's full suite
   (item 6).
```

2. Process item 6 becomes:

```
6. Run focused tests: the tests of what the fix changed, the step's own tests, and lint and type checks, as
   "Parallel tests" says. Do not run the full suite, except on the last step (your prompt's heading reads
   "Step N of N"): there, run it again before the commit, so the last full run describes the code that goes on. A
   failing test there that is not in the baseline is yours, whichever step caused it: fix it in this commit and name
   it in your summary. Record the runs with `record_tests` (see "Evidence before claims").
```

3. "## Evidence before claims", item 1 becomes:
`1. Run the command that proves it (the tests, the linter, the build), now, and let it finish.`

## Text D — `build_step_review.md`

In "## What to review", check 3 (**Tests.**), insert this paragraph after the sentence ending "(file and case) in a finding." and before "The `## Recorded test runs` section …":

```
   A step's evidence is a focused run: the step's own tests, the tests of what it touches, and lint and type checks.
   A step that did not run the whole suite is not a finding. Judge whether the recorded runs cover the diff: when
   the diff touches an area whose tests the runs plainly leave out, name those tests in an `important` finding. On
   the last step (your prompt's heading reads "Step N of N"), the implementer runs the whole suite before the commit:
   no recorded whole-suite run is an `important` finding. A test the implementer shows failing only in a parallel run
   and passing on its own (both runs recorded) is not a finding against the step.
```

## Text E — `review_final.md`

In check 5 (**Tests.**), append after "… is an `important` finding." (end of the "## Recorded test runs" sentence):

```
   Steps report focused runs (the step's own tests and the tests of what it touches), and that is expected: it is
   not a finding. The last step's recorded whole-suite run is the Build's whole-suite evidence.
```

## Text F — `plan.md`

1. Process item 4 becomes:

```
4. **Use test-driven steps.** Inside each step's detail: the failing test to write first, the command to run it
   and the expected failure, the minimal implementation, the command to run it again and the expected pass, and the
   commit message. Use exact file paths and real commands for this repository. Each step's test command is focused:
   the step's tests and the tests of what it touches, plus lint and type checks. Never write "run the full suite"
   into a step: Build runs it for the test baseline and on the last step by itself. A step command that covers more
   than a few test files uses the project's parallel form.
```

2. The "**Final verification**" bullet in "## What the plan document contains" becomes:

```
- **Final verification**: the commands that prove the whole feature works, with the full suite in its parallel
  form: the command the project documents (AGENTS.md, the README, `megoocolab.toml`), or else what its test runner
  supports as installed (for example `pytest -n auto` when `pytest-xdist` is a dependency). When the project has
  neither, say so in one line.
```

## Text G — `AGENTS.md`, "## Checks", the Backend bullet becomes

```
- **Backend** (`backend/`): the tests of what you changed with
  `megoocolab-runner services run test -- uv run pytest tests/<area> -q`, and anything broader always in parallel
  with `-q -n auto` (the whole suite: `megoocolab-runner services run test -- uv run pytest -q -n auto`). Never run
  two pytest commands at the same time.
```

## Steps

### 1. Add the "Parallel tests" prompt note for every working role
See the step detail.

### 2. build_implement: focused tests per step, full suite on the last step
See the step detail.

### 3. build_step_fix: focused tests, full suite again only on the last step
See the step detail.

### 4. Reviewer texts accept focused test runs as a step's evidence
See the step detail.

### 5. Plan text: focused step commands and a parallel final verification
See the step detail.

### 6. AGENTS.md: focused vs. parallel backend test commands; full suite run (last step)
See the step detail.

## Final verification

From `backend/`:

- `megoocolab-runner services run test -- uv run pytest tests/workflow tests/mcp -q -n auto` — workflow and MCP tests pass.
- `megoocolab-runner services run test -- uv run pytest -q -n auto` — the full backend suite (run once, on step 6). Known flake: `test_dashboard_answers_under_300ms_with_10k_tasks` (run it again on its own if it fails).
- `uvx ruff check --select E9,F app/workflow/context.py app/workflow/methodology_history.py tests/workflow/test_context.py tests/workflow/test_methodology.py`.
- `git grep -n "the full suite before you finish\|then the full suite" -- backend/app/workflow/methodology_texts` prints nothing.

After release (not part of the build): a sample task's recorded runs show about 3 full runs, each with a parallel command. The release note should name the five changed texts (customised instances keep their own versions but still get the "Parallel tests" note).
