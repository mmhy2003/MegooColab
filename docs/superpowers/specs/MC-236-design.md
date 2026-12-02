# MC-236 — Build steps run focused tests; the full suite runs three times; tests run in parallel whenever the project can

## Goal

A build step and a step fix run only the tests that cover what they changed. The full suite runs three times per task: for the step 1 baseline, on the last build step, and at the finish (today: 10 to 30 times). Every session that runs tests is told to run them in parallel whenever the project can, also when the project doesn't document how.

## What changed in this version

Version 1 told agents to use a parallel command only "when the project documents one", in one sentence of the "Long commands" note. Following your instruction, parallel is now the default everywhere:

- a new prompt section of its own, **"## Parallel tests"**, for every session that can change the repository;
- agents look for a parallel way themselves when the project documents none;
- the planner writes parallel commands into the plan;
- a project whose tests can't run in parallel is reported to you, so you can add it.

## Decisions

| Question | Decision | Why |
| --- | --- | --- |
| Where the full suite still runs in Build | Baseline (step 1), **the last build step**, finish. | You chose this. A regression from any step is found while an implementer can still fix it. Found first at the finish, it waits for you to choose a fix round (at most 2). Rejected: baseline and finish only; steps the plan marks as touching shared code. |
| What "focused" means | The step's own tests, the tests of the modules and areas the step touches, and the project's lint and type checks. When the plan names the step's test command, at least that. | From the task. The step reviewer judges whether the run covers the diff. |
| How hard MegooColab pushes parallel runs | **Always, unless the project can't.** A full suite always runs in parallel; a focused run does when it covers more than a few test files. | Your instruction. A run of two or three test files stays serial: starting workers costs more than it saves there. |
| A project that documents no parallel command | The agent checks whether the test runner can run in parallel **as installed** (for example `pytest -n auto` when `pytest-xdist` is a dependency; `go test` and Vitest already do; Jest's `--maxWorkers`) and uses that. | MITA never ran in parallel in 67 full runs. Waiting for each project to document a command would leave that as it is. |
| A project that can't run in parallel at all | The agent runs serially, never adds a dependency for it, and **says so in its summary**. | Adding a test dependency is the project's decision, not a step's. The summary is what you and the reviewers read, so the gap becomes visible. |
| A test that fails only in a parallel run | Run it again on its own and record both runs. If it passes alone, it isn't parallel-safe: the agent says so in its summary and doesn't treat it as a failure of its change. If many tests do this, the agent runs the suite serially for this task and says so. | Not every suite is parallel-safe. Without this rule, pushing parallel runs would produce false failures and stuck steps. |
| "Parallel" means | The test runner's own workers, in one command. Never two test commands at the same time. | Two commands at once share one database and containers in most projects (also in MC). |
| Where the rule lives | A prompt constant in `context.py`, next to the "Long commands" note, plus the plan text. | One place covers the baseline, the last step, the finish and every fix round, and it reaches instances whose methodology texts were customised. Rejected: the same paragraph in six methodology texts; a test-command setting per project (new setting, UI and prompt work: a separate task). |
| A fix round on the last step | It runs the full suite again. | The last full run in Build must describe the code that goes to the final review and the finish. |
| A regression the last step finds in another step's code | The last step's implementer fixes it in its own commit and says so in the summary. | Otherwise the run finds it and nobody may fix it. |
| Final-review fix, finish fix, PR fix | Unchanged: each still runs the full suite (now in parallel). | They are the last sessions that can change code before delivery, and there are few per task. |
| Engine and data | No change. | `record_tests`, the baseline comparison and "unverified step" already accept any recorded run. |

## Architecture

Texts change, plus one new prompt constant. Proposed wording (the plan may polish it; the rules are fixed).

**`backend/app/workflow/context.py`**: a new constant `PARALLEL_NOTE`, added right after `FOREGROUND_NOTE` for the same roles (every role that is not read-only):

> ## Parallel tests
> Run tests in parallel whenever the project can: a full suite always, and a focused run that covers more than a few test files.
> - If the project documents a parallel command (AGENTS.md, the README, `megoocolab.toml`, the plan), use it.
> - If it documents none, check whether its test runner can run in parallel as installed (for example `pytest -n auto` when `pytest-xdist` is a dependency; `go test` and Vitest already do; Jest's `--maxWorkers`) and use that. Never add a dependency for it.
> - Parallel means the test runner's own workers, in one command. Never start two test commands at the same time.
> - A test that fails in a parallel run: run it again on its own and record both runs. If it passes alone, it is not parallel-safe: say so in your summary. If many tests do this, run the suite serially for this task and say so.
> - Run the full suites of one task the same way (the baseline, the last step, the finish), so they can be compared.
> - If the project's tests can't run in parallel at all, say so in your summary, so a person can add it.

**`methodology_texts/defaults/build_implement.md`**
- "Your job" item 4: run focused tests (definition above) and record the runs; do not run the full suite for a step.
- New section **"## Which tests to run"**: the definition of focused; the three places the full suite runs; **the last step** (the prompt's heading reads "Step N of N"): after the step's work and before the commit, run the full suite once and record it. A failure there that is not in the baseline is yours, whichever step caused it: fix it in this commit and name it in the summary. Without a baseline, a failure the task's changes can't explain goes to a person (as today). It points to "Parallel tests" for how to run it.
- "Hard rules": "Do not do work that belongs to other steps" gets the last-step exception.
- "Evidence before claims": "now and in full" becomes "now, and let it finish", so it isn't read as "the full suite".
- "The test baseline" is unchanged: step 1 still records the full suite before changing anything.

**`build_step_fix.md`**
- Process item 6: run focused tests (the tests of what the fix changed, the step's own tests, lint and type checks). No full suite, except on the last step, where it runs again before the commit.
- The same "let it finish" wording.

**`build_step_review.md`** (Tests check)
- A step's evidence is a focused run. A step that did not run the whole suite is not a finding.
- Judge whether the recorded runs cover the diff. When the diff touches an area whose tests the run plainly leaves out, name those tests in an `important` finding.
- On the last step (Step N of N), no recorded whole-suite run is an `important` finding.
- A test the implementer shows failing only in a parallel run and passing alone (both runs recorded) is not a finding against the step.

**`review_final.md`** (Tests check)
- Steps report focused runs and that is expected. The last step's recorded whole-suite run is the Build's whole-suite evidence.

**`plan.md`** (the planner is read-only, so it gets the rule in its own text)
- Process item 4: each step's test command is focused; never write "run the full suite" into a step. A step command that covers more than a few test files uses the parallel form.
- "Final verification": the full suite with the parallel command, found by the same rules as above (documented, or supported by the runner as installed). When the project has neither, the plan says so in one line.

**`backend/app/workflow/methodology_history.py`**: one new hash for each of the five changed texts, so instances on the previous defaults are upgraded at startup.

**`AGENTS.md`** (this repository, "Checks"): the backend line says it both ways: the tests of what you changed with `uv run pytest tests/<area> -q`, and anything broader always with `-q -n auto`; never two pytest commands at once.

## Data and interfaces

None. No model, endpoint, tool or setting changes. The baseline setting's help text in the UI stays correct.

## Error handling and edge cases

- **Customised texts.** `upgrade_defaults` never touches a text an admin edited. Such an instance keeps its own build texts but still gets the "Parallel tests" section, because it is not part of the texts. The release note names the five changed texts.
- **A suite that isn't parallel-safe.** The first task pays for finding out (a parallel run, then the failing tests alone, then possibly one serial run). The agent's summary says so. Documenting "run serially" in the project's AGENTS.md stops later tasks from trying: a documented command always wins.
- **Baseline and later runs in different modes.** The note asks for the same mode within one task. A test that failed only because of the mode is handled by the rerun-alone rule; with a baseline, the existing rule "a test that passed in the baseline and now fails may be flaky: run it again" also applies.
- **Tasks already in Build** get the new texts and the note on their next run.
- **One-step plan.** Step 1 is also the last step: baseline before any change, full suite before the commit.
- **No baseline.** Steps still run focused tests; the last step's full run needs to be green or a person decides, as every step did until now.
- **Reviewer texts** keep avoiding the phrases `test_review_instructions_never_ask_the_reviewer_to_run_tests` forbids ("run the full", "suite is green", …): they say "the whole suite" and describe what the implementer recorded.
- **Prompt size.** The note adds about 1,000 characters to working roles' prompts, well inside the limit.
- **MC-214** (runner disconnects) is about several agent runs on one runner, not about test workers, so more parallel test runs don't make it worse.

## Testing

- `tests/workflow/test_context.py`: working roles (`implement`, `step_fix`, `final_fix`, `finish`) get `PARALLEL_NOTE` right after `FOREGROUND_NOTE`; read-only roles don't; the note contains its rules ("whenever the project can", "as installed", "Never add a dependency", "on its own", "at the same time", "say so in your summary"). The existing test that pins where the library note sits is updated for the new section.
- `tests/workflow/test_methodology.py`: a new test pins the text rules. `build_implement` and `build_step_fix` contain the focused-tests rule and the last-step rule, and no longer contain "the full suite before you finish" or "then the full suite"; `build_step_review` and `review_final` say a focused run is not a finding; `plan` asks for focused step commands and a parallel final verification. `test_baseline_texts`, `test_defaults_teach_the_disciplines` and `test_default_history_ends_with_the_current_texts` keep passing (the last with the five new hashes).
- `tests/workflow/test_build.py`: the forbidden reviewer phrases still pass unchanged.
- Per step: `tests/workflow` and `tests/mcp`. The full backend suite (`-q -n auto`) on the last step.
- After release: a sample task's recorded test runs show about 3 full runs, each with a parallel command; in MITA, full runs use `-n auto` if `pytest-xdist` is installed there, or the summaries say it is missing.

## Out of scope

- Adding a parallel test runner to a project that has none (MITA, MF, HLW): each project does it in its own repository, prompted by the agents' summaries.
- A test-command setting per project, or MegooColab running or measuring tests itself.
- The methodology texts of the final-review fix, finish fix, PR fix and finish (they get the parallel rule through the note).
- Waiting time between runs, and MC-214.
