import { useQuery } from "@tanstack/react-query";

import { api } from "@/lib/api";
import { qk } from "@/lib/queries";
import type { components } from "@/lib/api-types";
import type { DocumentInfo, MockupInfo, Workflow, WorkflowNeeds, WorkflowStage } from "@/lib/types";

export type FinishingOption = Workflow["finishing_option"];

export const STAGES: { id: WorkflowStage; label: string }[] = [
  { id: "brainstorm", label: "Brainstorm" },
  { id: "design", label: "Design" },
  { id: "plan", label: "Plan" },
  { id: "build", label: "Build" },
  { id: "review", label: "Review" },
  { id: "done", label: "Done" },
];

export function stageIndex(stage: WorkflowStage): number {
  return STAGES.findIndex((s) => s.id === stage);
}

export function stageLabel(stage: WorkflowStage): string {
  return STAGES[stageIndex(stage)].label;
}

const NEEDS_TEXT: Record<WorkflowNeeds, string> = {
  question: "Answer the agent's question",
  design_approval: "Approve the design",
  plan_approval: "Approve the plan",
  escalation: "Decide how to continue",
  human_code_review: "Approve the PR",
  merge_confirmation: "Agent merged · confirming",
  reply: "Waiting for your reply",
  project_answer: "Waiting for another project's answer",
};

/** Waits that ask nobody: never a Needs you item. */
export const QUIET_NEEDS: readonly WorkflowNeeds[] = ["merge_confirmation", "reply", "project_answer"];

export function needsText(needs: WorkflowNeeds): string {
  return NEEDS_TEXT[needs];
}

export function useWorkflow(key: string) {
  return useQuery({ queryKey: qk.workflow(key), queryFn: () => api<Workflow>(`/api/tasks/${key}/workflow`) });
}

/** The task's mockups, oldest first: question mockups and shown ones share one version sequence. */
export function useMockups(key: string) {
  return useQuery({ queryKey: qk.mockups(key), queryFn: () => api<MockupInfo[]>(`/api/tasks/${key}/mockups`) });
}

export type Decision = components["schemas"]["DecisionOut"];
export type TestRun = components["schemas"]["TestRunOut"];
export type TestMark = "new" | "baseline" | "unlisted";
export const MARK_LABEL: Record<TestMark, string> = {
  new: "new",
  baseline: "also fails in the baseline",
  unlisted: "not in the baseline's list",
};
export type RunRecords = components["schemas"]["RecordsOut"];

/** What the agent decided on its own and the test runs it recorded (Plan 8). */
export function useRunRecords(key: string) {
  return useQuery({ queryKey: qk.records(key), queryFn: () => api<RunRecords>(`/api/tasks/${key}/records`) });
}

/** One line for a recorded test run: "✓ 142 passed, 1 skipped — cmd" or "✗ 3 failed: a, b, c — cmd". */
export function testRunText(run: TestRun): string {
  const tail = ` — ${run.command}${run.on_base ? " (on the start commit)" : ""}`;
  if (!run.passed) {
    const names = run.failing.length ? `: ${run.failing.join(", ")}` : "";
    const fresh = (run.marks ?? []).filter((m) => m === "new").length;
    return `✗ ${run.failed != null ? `${run.failed} failed` : "failed"}${fresh ? ` (${fresh} new)` : ""}${names}${tail}`;
  }
  if (run.total == null) return `✓ passed${tail}`;
  const passed = run.total - (run.failed ?? 0) - (run.skipped ?? 0);
  return `✓ ${passed} passed${run.skipped ? `, ${run.skipped} skipped` : ""}${tail}`;
}

export function useDocuments(key: string) {
  return useQuery({ queryKey: qk.documents(key), queryFn: () => api<DocumentInfo[]>(`/api/tasks/${key}/documents`) });
}

/** Plain words for each escalation reason; an unknown code stays readable. */
export const ESCALATION_REASON_TEXT: Record<string, string> = {
  retries_exhausted: "The agent's runs failed 3 times in a row.",
  pr_closed: "The pull request was closed without being merged.",
  back_merge_pr_closed: "The back-merge pull request (into the default branch) was closed without being merged.",
  no_output: "The agent finished twice without a question or a design.",
  enforcement_violation: "The agent changed the repository during a read-only stage.",
  uncommitted_changes: "The agent left its changes uncommitted, so they can't be reviewed.",
  step_incomplete: "The agent ended its run without finishing the step.",
  review_incomplete: "The reviewer ended its run without a verdict.",
  review_rounds_exhausted: "The step still had review findings after 3 review rounds.",
  final_review_not_clean: "The final review still had findings after one fix round.",
  finish_incomplete: "The agent ended its run without finishing the work.",
  finish_tests_failed: "Tests failed at finish.",
  finish_fix_not_clean: "The review of the fix round still had findings.",
  engine_error: "MegooColab hit an internal error handling the last run.",
  pr_fix_rounds_exhausted: "Changes were requested again after 3 fix rounds.",
  pr_fix_incomplete: "The fix run ended without pushing a fix with passing tests.",
  agent_merge_failed: "The agent approved the pull request but couldn't merge it.",
  agent_review_incomplete: "The reviewer ended its run without a verdict.",
  agent_review_unavailable: "The chosen reviewer can't work on this repository.",
  merge_not_confirmed: "The agent merged the pull request, but MegooColab couldn't confirm it.",
};

export function escalationReasonText(code: string | null): string {
  if (!code) return "The workflow needs a decision.";
  return ESCALATION_REASON_TEXT[code] ?? code.replace(/_/g, " ");
}

/** "Accept" is offered only where treating the work as passed makes sense. */
export const ACCEPTABLE_REASONS = ["review_rounds_exhausted", "final_review_not_clean", "enforcement_violation", "pr_closed",
  "back_merge_pr_closed", "pr_fix_rounds_exhausted", "pr_fix_incomplete", "agent_merge_failed", "agent_review_incomplete",
  "agent_review_unavailable", "merge_not_confirmed", "finish_tests_failed", "finish_fix_not_clean"];

/** MC-98: the card offers a fix round while nothing was delivered and a round is left. */
export function fixRoundOffered(
  wf: Pick<Workflow, "escalation_reason" | "finish_tests" | "finish_fix_rounds" | "finish_fix_max">,
): boolean {
  return wf.escalation_reason === "finish_tests_failed" && wf.finish_tests?.delivered === false &&
    (wf.finish_fix_rounds ?? 0) < (wf.finish_fix_max ?? 2);
}

export type FinishTests = NonNullable<Workflow["finish_tests"]>;
export type FailureKind = FinishTests["failures"][number]["kind"];

export function failureKindLabel(kind: FailureKind, startBranch: string | null): string {
  if (kind === "base") return `also fails on ${startBranch ?? "the start branch"}`;
  return kind; // "new" | "flaky"
}

const KIND_ORDER: FailureKind[] = ["new", "base", "flaky"];
function kindCounts(failures: FinishTests["failures"], startBranch: string | null): string[] {
  return KIND_ORDER.map((k) => [k, failures.filter((f) => f.kind === k).length] as const)
    .filter(([, n]) => n > 0)
    .map(([k, n]) => `${n} ${failureKindLabel(k, startBranch)}`);
}

/** The card's first line: "Tests failed at finish: 3 failing (1 new, 1 also fails on develop, 1 flaky)". */
export function finishTestsSummary(t: Pick<FinishTests, "failures" | "failing_total">, startBranch: string | null): string {
  const failures = t.failures ?? [];
  if (!failures.length && !t.failing_total) return "The agent reported that the tests did not pass.";
  const total = Math.max(t.failing_total ?? 0, failures.length);
  const parts = kindCounts(failures, startBranch);
  if (total > failures.length) parts.push(`${total - failures.length} not listed`);
  return `Tests failed at finish: ${total} failing (${parts.join(", ")})`;
}

/** After the finish: "Finished with 2 known failing tests: …" or "Finished with 3 failing tests accepted by Ann". */
export function finishedWithSummary(
  t: Pick<FinishTests, "failures" | "failing_total" | "settled" | "accepted_by">,
  startBranch: string | null,
): string {
  const n = Math.max(t.failing_total ?? 0, t.failures?.length ?? 0);
  const tests = `${n} ${t.settled === "known" ? "known " : ""}failing test${n === 1 ? "" : "s"}`;
  if (t.settled === "known") return `Finished with ${tests}: ${kindCounts(t.failures ?? [], startBranch).join(", ")}`;
  return `Finished with ${n ? tests : "failing tests"} accepted by ${t.accepted_by ?? "a person"}`;
}

export const FINISHING_LABEL: Record<FinishingOption, string> = {
  merge_local: "Merge locally",
  pull_request: "Push and open a pull request",
  keep_branch: "Keep the branch",
};

/** What each finishing option does, once the work is built, reviewed and its tests pass again; shown under the
 * choice wherever it is made (a project's settings, the defaults for new projects, one task). */
export const FINISHING_HELP: Record<FinishingOption, string> = {
  pull_request:
    "The agent pushes the task's branch and opens a pull request (a merge request on GitLab) into the branch the task " +
    "started from. Nothing is merged: you review and merge it on GitHub, GitLab or Gitea. On a plain git server, " +
    "which has no pull requests, it only pushes the branch.",
  merge_local:
    "The agent merges the task's branch into the branch it started from, in your own checkout on the agent's machine, " +
    "then runs the tests again on the merged result. Nothing is pushed: you push when you're ready. If your checkout " +
    "has uncommitted changes, it asks you before touching anything.",
  keep_branch:
    "The agent leaves the finished work committed on its own branch on the agent's machine. Nothing is merged or " +
    "pushed: what happens next is up to you.",
};

/** Who reviews a task's pull request (piece 4): the choices and what each does. */
export type PrReview = "none" | "human" | "agent";
export const PR_REVIEW_LABEL: Record<PrReview, string> = { none: "None", human: "Human", agent: "Agent" };
export const PR_REVIEW_HELP: Record<PrReview, string> = {
  none: "The task moves to Done as soon as the agent finishes; nobody reviews the pull request first.",
  human:
    "The task waits until a person merges the pull request (MegooColab notices when the repository is connected, or " +
    "someone clicks Mark merged).",
  agent:
    "An agent reviews the pull request on the host, and merges it when it approves; changes it asks for go back to " +
    "the task's agent (at most 3 rounds, then it asks you).",
};
/** Human and Agent always end the work as a pull request. */
export const PR_REVIEW_FORCES_PR = "With Human or Agent, the work always ends as a pull request, whatever the finishing option says.";
export const OWN_AGENT_REVIEWS = "The task's own agent (fresh session)";

/** The send-back setting (piece 3): what a review or a /fix comment on the task's pull request does. */
export const SEND_BACK_HELP =
  "A 'changes requested' review, or a comment starting with /fix, sends the task back to its agent. The agent fixes " +
  "the code and pushes to the same pull request. At most 3 rounds, then it asks you. On GitLab, use a /fix comment.";

/** The commit-the-documents setting, on and off. */
export const TOLERATE_KNOWN_HELP =
  "On: at finish, a test that also fails on the branch the task started from, or that passes when run again " +
  "(flaky), doesn't stop the task; the pull request lists it. Off: any failing test stops the finish and asks you.";

export const RECORD_BASELINE_LABEL = "Record a test baseline when Build starts";
export const RECORD_BASELINE_HELP =
  "On: before step 1 changes anything, the agent runs the full test suite once and records which tests already " +
  "fail. During Build, a failing test that isn't in that baseline is marked new for the agent, the step reviewer " +
  "and you, and a test that was already failing doesn't hold a step up. This costs one more full run per task. " +
  "Off: no baseline, and every step needs a fully green run.";

export const DOCS_HELP =
  "On: the approved design and plan are added to the task's branch as files (docs/superpowers/specs/KEY-design.md " +
  "and docs/superpowers/plans/KEY-plan.md), so they travel with the code into the merge or the pull request. Off: " +
  "they stay in MegooColab only.";

/** Auto-start (MC-307): the project option, its limit and the notes that follow the finishing option. */
export const AUTO_START_LABEL = "Start the next sprint task automatically when one finishes";
export const AUTO_START_LIMIT_LABEL = "At most this many tasks in progress at once";
export const AUTO_START_HELP =
  "When a task's workflow finishes and its work is merged, the first card in To Do of the active sprint that is " +
  "assigned to an agent and not blocked moves to In Progress, and its agent starts.";
export const AUTO_START_NEEDS_SPRINTS = "Needs sprints";
export function autoStartBy(name: string): string {
  return `Tasks start on behalf of ${name}, who turned this on.`;
}
/** What the finishing option means for auto-start; null when the next task starts right at the finish. */
export function autoStartNote(finishing: FinishingOption, review: PrReview): { warn: boolean; text: string } | null {
  if (review !== "none" || finishing === "merge_local") return null;
  if (finishing === "keep_branch") return { warn: true, text: "With Keep the branch nothing is merged, so no task starts next." };
  return { warn: false, text: "With a pull request and no review, the next task starts when MegooColab sees the pull request merged." };
}
export function autoStartSummary(on: boolean, limit: number): string {
  return on ? `On, at most ${limit} in progress` : "Off";
}

/** Where the work starts and is delivered (Branch from): recorded once the task's branch exists, else a preview. */
/** `toldAgent`: a started connect-only workflow, whose agent makes its own branch and never reports where it started. */
export function branchLine(
  start: string | null | undefined,
  backMergeInto: string | null | undefined,
  branchFrom: string | null | undefined,
  toldAgent = false,
): string {
  if (start && backMergeInto) return `Starts from ${start}. Delivers to ${start}, then ${backMergeInto}.`;
  if (start) return `Starts from ${start}. Delivers to ${start}.`;
  if (toldAgent) return `The agent was told to start from ${branchFrom ?? "the default branch"}.`;
  if (branchFrom) return `Will start from ${branchFrom}.`;
  return "Will start from the default branch.";
}

/** One line for the panel: "Running: Build, step 2 of 5", "Waiting: Approve the plan". */
export function statusLine(wf: Pick<Workflow, "stage" | "status" | "needs" | "current_step" | "steps_total">): string {
  switch (wf.status) {
    case "idle":
      return "Not started";
    case "paused":
      return "Paused";
    case "finished":
      return "Finished";
    case "waiting_human":
      return `Waiting: ${wf.needs ? needsText(wf.needs) : stageLabel(wf.stage)}`;
    default: {
      const step = wf.stage === "build" && wf.current_step && wf.steps_total ? `, step ${wf.current_step} of ${wf.steps_total}` : "";
      return `Running: ${stageLabel(wf.stage)}${step}`;
    }
  }
}
