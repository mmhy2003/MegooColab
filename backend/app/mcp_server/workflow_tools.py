"""Workflow MCP tools: how coding agents talk back to the workflow engine (AGT-31..33, WF-5).

Two kinds of caller:
- A run token (`mgr_`; runner-driven, enforced; `current_run` is set). `key` must be the run's own task
  (wrong_task), and the tool one its role may use (TOOL_ROLES, else not_allowed_in_role). The token resolver
  checked that the run was running when the request arrived; a run can end mid-call, so every tool that changes
  state re-checks it under the workflow lock (run_not_running).
- A personal token (`mgc_`; connect-only, unenforced, AGT-32). Only on a task whose human assignee is the
  caller (not_your_task), never on a runner-driven one (runner_driven). The first stage tool starts the
  connect_only workflow; stages are gated by the connect-only service functions, and no run is ever queued.
  With no review or finish runs, submit_review and report_finish are refused (not_allowed_in_role): approving the
  plan starts Build, complete_step advances step by step, and the last step finishes the workflow.

Errors are tool errors carrying the REST error code. Every text is NUL-stripped and capped by its service
(too_large), and the whole request body by the transport.
"""

from typing import Any

from fastapi import HTTPException, status
from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.a2ui import service as a2ui_service
from app.agent_runs.models import AgentRun
from app.auth.models import User
from app.mcp_server.auth import current_run, live_run, require_run_task, tool_session
from app.projects.models import Project, ProjectRepository
from app.tasks import cards
from app.tasks.models import Task
from app.tasks.service import get_task_for
from app.workflow import (
    build,
    documents,
    engine,
    finish,
    methodology,
    mockups,
    questions,
    records,
)
from app.workflow.context import ROLE_KEY
from app.workflow.models import (
    DocKind,
    DocStatus,
    Driver,
    MethodologyVersion,
    Needs,
    RunRole,
    Stage,
    TaskWorkflow,
    WorkflowDocument,
    WorkflowStatus,
)

ASKED = "Question posted. End your turn now; the answer arrives as your next message."

# a reviewer never asks: it judges what is there; a card is shown by those who may ask
ASKING = frozenset({
    RunRole.brainstorm, RunRole.plan, RunRole.implement, RunRole.step_fix, RunRole.final_fix, RunRole.finish,
    RunRole.pr_fix, RunRole.freestyle,
})
TOOL_ROLES: dict[str, frozenset[RunRole]] = {
    "get_workflow": frozenset(RunRole),
    "get_document": frozenset(RunRole),
    "ask_human": ASKING,
    "show_card": ASKING,
    "submit_design": frozenset({RunRole.brainstorm}),
    "submit_plan": frozenset({RunRole.plan}),
    "complete_step": frozenset({RunRole.implement, RunRole.step_fix}),
    "submit_review": frozenset({RunRole.step_review, RunRole.final_review}),
    "report_finish": frozenset({RunRole.finish}),
    "report_test_failures": frozenset({RunRole.finish}),
    "report_pr_fix": frozenset({RunRole.pr_fix}),
    "submit_pr_review": frozenset({RunRole.pr_review}),
    "show_mockup": frozenset({RunRole.brainstorm, RunRole.freestyle}),  # brainstorm (and its design revision) and freestyle chats (MC-290)
    # reviewers judge records; their read-only sessions cannot run the tests
    "record_decision": frozenset({RunRole.implement, RunRole.step_fix, RunRole.final_fix, RunRole.finish, RunRole.pr_fix,
                                RunRole.freestyle}),
    "record_tests": frozenset({RunRole.implement, RunRole.step_fix, RunRole.final_fix, RunRole.finish, RunRole.pr_fix,
                              RunRole.freestyle}),
}
RUNNER_ONLY = frozenset({"submit_review", "report_finish", "report_test_failures", "report_pr_fix", "submit_pr_review"})  # connect-only workflows have no such runs

RUN_NEXT: dict[RunRole, str] = {
    RunRole.brainstorm: "Ask questions with ask_human, show screens with show_mockup, then submit_design.",
    RunRole.plan: "Ask questions with ask_human if anything is unclear, then submit_plan with the plan and its steps.",
    RunRole.implement: "Implement step {step}, run its tests, then call complete_step with step={step}.",
    RunRole.step_fix: "Fix the review findings for step {step}, run the tests, then call complete_step with step={step}.",
    RunRole.step_review: "Review step {step}, then call submit_review with your verdict and findings.",
    RunRole.final_review: "Review the whole change, then call submit_review with your verdict and findings.",
    RunRole.final_fix: "Fix the final review's findings and run the tests; your run ends when you are done.",
    RunRole.finish: "Re-verify the tests (sort any failures), then perform the finishing option ({option}) and call "
    "report_finish, or call report_test_failures when a failure needs a person.",
    RunRole.pr_fix: "Fix what was asked on the pull request, run the tests, push to the same branch, then call "
    "report_pr_fix.",
    RunRole.pr_review: "Review the pull request on the host, post your review (merge it when you approve), then call "
    "submit_pr_review.",
    RunRole.freestyle: "Do what the latest message asks, then reply and end your turn.",
}
# a fix round on the tests that failed at finish (MC-98) runs final_fix and final_review with texts of its own
ROUND_NEXT: dict[str, str] = {
    "finish_fix": "Fix the tests that failed at finish and run the full suite; your run ends when you are done.",
    "finish_fix_review": "Review the fix, then call submit_review with your verdict and findings.",
}
WAIT_NEXT: dict[Needs, str] = {
    Needs.question: "Wait for the human's answer (it appears in get_task), then call get_workflow again.",
    Needs.design_approval: "Wait for a human to approve or reject the design, then call get_workflow again.",
    Needs.plan_approval: "Wait for a human to approve or reject the plan, then call get_workflow again.",
}
STAGE_NEXT: dict[Stage, str] = {
    Stage.brainstorm: "Ask questions with ask_human, then submit_design.",
    Stage.design: "Revise the design as the rejection asks (read it with get_task), then submit_design.",
    Stage.plan: "Ask questions with ask_human if anything is unclear, then submit_plan with the plan and its steps.",
    Stage.build: "Implement step {step} of {total}, run its tests, then call complete_step with step={step}.",
}


async def _task(db: AsyncSession, user: User, key: str, tool: str, *, write: bool) -> Task:
    """The task a workflow tool acts on, within the caller's scope. A run token is checked before the key is
    looked up at all."""
    run = current_run.get()
    if run is not None:
        await require_run_task(db, key)
        if run.workflow_role is None or RunRole(run.workflow_role) not in TOOL_ROLES[tool]:
            raise ToolError("not_allowed_in_role")
    elif tool in RUNNER_ONLY:
        raise ToolError("not_allowed_in_role")
    task, _ = await get_task_for(db, user, key, write=write)
    if run is not None and task.id != run.task_id:  # defence in depth: require_run_task compared the keys
        raise ToolError("wrong_task")
    return task


async def _readable(db: AsyncSession, user: User, key: str, tool: str) -> tuple[Task, TaskWorkflow | None]:
    task = await _task(db, user, key, tool, write=False)
    wf = await db.get(TaskWorkflow, task.id)
    if current_run.get() is None:
        engine.check_connect_only(user, task, wf)
    return task, wf


async def _branches(db: AsyncSession, task: Task, wf: TaskWorkflow | None) -> dict[str, str | None]:
    """Where the work starts and, for a production fix, the default branch it is also brought back into: as
    recorded when the runner created the branch. A connect-only workflow has no runner: then Branch from (or the
    project's single repository's default branch) and that repository's default, when it differs."""
    if task.start_branch is not None or wf is None or wf.driver != Driver.connect_only:
        return {"start": task.start_branch, "back_merge_into": task.back_merge_into}
    defaults = (
        await db.execute(select(ProjectRepository.default_branch).where(ProjectRepository.project_id == task.project_id))
    ).scalars().all()
    default = defaults[0] if len(defaults) == 1 else None
    start = task.branch_from or default
    return {"start": start, "back_merge_into": default if default and start and default != start else None}


async def _workflow_view(db: AsyncSession, task: Task, wf: TaskWorkflow | None) -> dict[str, Any]:
    stage = Stage(wf.stage) if wf else Stage.brainstorm
    wf_status = WorkflowStatus(wf.status) if wf else WorkflowStatus.idle
    needs = Needs(wf.needs) if wf and wf.needs else None
    step = wf.current_step if wf else None
    approved = (
        await db.execute(
            select(WorkflowDocument)
            .where(WorkflowDocument.task_id == task.id, WorkflowDocument.status == DocStatus.approved)
            .order_by(WorkflowDocument.kind, WorkflowDocument.version)
        )
    ).scalars().all()
    plan = next((d for d in reversed(approved) if d.kind == DocKind.plan), None)
    total = len(plan.steps or []) if plan else None
    out: dict[str, Any] = {
        "stage": stage.value,
        "status": wf_status.value,
        "needs": needs.value if needs else None,
        "current_step": step,
        "steps_total": total,
        "documents": [{"kind": str(d.kind), "version": d.version} for d in approved],
        "branches": await _branches(db, task, wf),
    }
    run = current_run.get()
    if run is not None:
        role = RunRole(run.workflow_role)
        option = engine.finishing_option(await db.get(Project, task.project_id), wf) if wf else None
        # the very text its prompt was built from (a design revision's own, unchanged by a later admin edit)
        meth = await db.get(MethodologyVersion, run.methodology_version_id) if run.methodology_version_id else None
        out["role"] = role.value
        out["instructions"] = (meth or await methodology.current(db, ROLE_KEY[role])).body_md
        out["next"] = (
            ROUND_NEXT[meth.key] if meth is not None and meth.key in ROUND_NEXT
            else RUN_NEXT[role].format(step=run.step, option=option.value if option else "")
        )
        return out
    texts = [(k, (await methodology.current(db, k)).body_md.strip()) for k in methodology.KEYS[stage]]
    out["instructions"] = "\n\n".join(f"## {k}\n\n{body}" for k, body in texts)
    if wf_status == WorkflowStatus.finished:
        out["next"] = "The workflow is finished; there is nothing left to do."
    elif wf_status == WorkflowStatus.waiting_human and needs in WAIT_NEXT:
        out["next"] = WAIT_NEXT[needs]
    else:
        out["next"] = STAGE_NEXT.get(stage, "Call get_workflow again later.").format(step=step, total=total)
    return out


def register_workflow_tools(mcp: MCPServer) -> None:
    @mcp.tool()
    async def get_workflow(key: str) -> dict[str, Any]:
        """The task's workflow: stage, status, what it waits for (needs), the current build step, the approved
        documents, the methodology instructions to follow now, and what to do next."""
        async with tool_session() as (db, user):
            task, wf = await _readable(db, user, key, "get_workflow")
            return await _workflow_view(db, task, wf)

    @mcp.tool()
    async def get_document(key: str, kind: str, version: int | None = None) -> dict[str, Any]:
        """A design or plan document (`kind` is design or plan) with its body and steps; the latest version
        unless `version` is given. A decided one carries the reviewer's comment (why it was rejected) and who
        decided."""
        async with tool_session() as (db, user):
            task, _ = await _readable(db, user, key, "get_document")
            try:
                kind = DocKind(kind)
            except ValueError:
                raise ToolError("invalid_kind") from None
            stmt = select(WorkflowDocument).where(WorkflowDocument.task_id == task.id, WorkflowDocument.kind == kind)
            if version is not None:
                stmt = stmt.where(WorkflowDocument.version == version)
            doc = (await db.execute(stmt.order_by(WorkflowDocument.version.desc()).limit(1))).scalar_one_or_none()
            if doc is None:
                raise HTTPException(status.HTTP_404_NOT_FOUND, "document_not_found")
            return {
                "kind": str(doc.kind), "version": doc.version, "status": str(doc.status), "body_md": doc.body_md,
                "steps": list(doc.steps) if doc.steps is not None else None,
                "follow_ups": list(doc.follow_ups or []),
                "decision_comment": doc.decision_comment,
                "decided_by": str(doc.decided_by) if doc.decided_by else None,
            }

    @mcp.tool()
    async def ask_human(
        key: str,
        question: str,
        choices: list[dict[str, Any]] | None = None,
        mockup_html: str | None = None,
        mockup_title: str | None = None,
        mockup_choices: list[str] | None = None,
        form: dict[str, Any] | None = None,
    ) -> str:
        """Ask a human a question, then end your turn. `choices`: up to 6 of {id, label, description?,
        recommended?}. An optional HTML mockup (with a title) is shown sandboxed; elements with
        data-megoo-choice="<id>" pick one of `mockup_choices`. `form`: {components, data?}, a form of several
        inputs instead of choices (call get_form_guide first); never with choices or mockup_choices."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "ask_human", write=True)
            mockup = None
            if mockup_html is not None or mockup_title is not None or mockup_choices:
                mockup = {"html": mockup_html, "title": mockup_title, "choices": mockup_choices}
            # the workflow lock before the question rows: the order questions.answer takes them in
            if current_run.get() is not None:
                await questions.ask(db, await live_run(db, task), task, question, choices, mockup, form)
            else:
                wf = await engine.lock_connect_only(db, user, task)
                if wf.status == WorkflowStatus.finished:
                    raise HTTPException(status.HTTP_409_CONFLICT, "workflow_finished")
                await questions.ask(db, None, task, question, choices, mockup, form)
                if wf.status == WorkflowStatus.running:  # an approval it already waits for stays the need
                    await engine.wait_for(db, wf, Needs.question)
            return ASKED

    @mcp.tool()
    async def get_form_guide() -> dict[str, Any]:
        """What a form for ask_human may contain: instructions, MegooColab's A2UI catalog and an example."""
        async with tool_session():
            return a2ui_service.form_guide()

    @mcp.tool()
    async def show_card(key: str, title: str, text: str, card: dict[str, Any]) -> dict[str, Any]:
        """Show a read-only card in the task's or chat's thread, next to your reply, and keep working: `card` is
        {components, data?} (call get_card_guide first). `title` (at most 120 characters) is its heading; `text` (at
        most 500) stands in for it wherever it can't be drawn (notifications, search, other agents). Still reply in
        text. At most 3 cards in one run."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "show_card", write=True)
            run = await live_run(db, task) if current_run.get() is not None else None
            row = await cards.show(db, task, run, user, title, text, card)
            return {"card_id": str(row.id)}

    @mcp.tool()
    async def get_card_guide() -> dict[str, Any]:
        """What a card for show_card may contain: instructions, MegooColab's A2UI catalog for cards and an example."""
        async with tool_session():
            return a2ui_service.card_guide()

    @mcp.tool()
    async def show_mockup(key: str, html: str, title: str) -> dict[str, Any]:
        """Show the next version of a mockup (one self-contained HTML document, at most 2 MB, and a title) to the
        people on the task or chat, without asking anything: keep working. Refused while a design awaits approval."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "show_mockup", write=True)
            if current_run.get() is not None:
                row = await mockups.show(db, await live_run(db, task), task, html, title)
            else:
                wf = await engine.lock_connect_only(db, user, task)
                if wf.status == WorkflowStatus.finished:
                    raise HTTPException(status.HTTP_409_CONFLICT, "workflow_finished")
                if wf.stage not in (Stage.brainstorm, Stage.design):
                    raise HTTPException(status.HTTP_409_CONFLICT, "wrong_stage")
                row = await mockups.show(db, None, task, html, title)
            return {"version": row.version}

    @mcp.tool()
    async def record_decision(
        key: str, decision: str, reason: str, cost_if_wrong: str, plan_said: str | None = None
    ) -> dict[str, Any]:
        """Record a decision you made on your own: what you decided, why, what it costs if it is wrong (each at
        most 1,000 characters; the cost at most 500), and what the plan said, if you departed from it. People and
        the reviewers see it on the task."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "record_decision", write=True)
            run, wf = await _record_target(db, user, task)
            row = await records.record_decision(
                db, task, wf, run=run, posted_by=user.id, decision=decision, reason=reason,
                cost_if_wrong=cost_if_wrong, plan_said=plan_said,
            )
            return {"id": str(row.id)}

    @mcp.tool()
    async def record_tests(
        key: str, command: str, passed: Any, total: Any = None, failed: Any = None, skipped: Any = None,
        failing: Any = None, on_base: Any = False, baseline: Any = False,
    ) -> dict[str, Any]:
        """Record a test run you just did: the command (at most 200 characters), `passed` (true or false), the
        optional counts `total`, `failed` and `skipped` (non-negative integers), and `failing`: up to 20 failing
        test names (never output). `on_base`: true for a run on the commit the task branch started from (the
        finish stage's check). Record every run you rely on before you claim the tests pass. `baseline`: true only
        when your prompt asks for the task's test baseline (step 1, before you change anything): the full suite on
        the untouched branch, with up to 100 failing test names and `failed` when it failed. With a test
        baseline, a failed run's answer says which failing tests are new (`new_failing`, `baseline_failing`,
        `unlisted_failing`, `note`)."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "record_tests", write=True)
            run, wf = await _record_target(db, user, task)
            row = await records.record_tests(
                db, task, wf, run=run, posted_by=user.id, command=command, passed=passed, total=total,
                failed=failed, skipped=skipped, failing=failing, on_base=on_base,
                baseline=baseline,
            )
            return await records.tests_answer(db, wf, row)

    @mcp.tool()
    async def submit_design(
        key: str, markdown: str, follow_ups: list[dict[str, Any]] | None = None
    ) -> dict[str, Any]:
        """Submit your design (markdown, at most 200,000 characters) for a human's approval. `follow_ups`: only
        when the person agreed to split the work into phases, up to 10 tasks for the later phases, each {title,
        type (story, task or bug), description_md}. Pass the full list with every version: leaving it out
        proposes none. Nothing is created until a person approves the design, and they can change the list
        first."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "submit_design", write=True)
            doc = await _submit(db, user, task, DocKind.design, markdown, None, follow_ups)
            return {
                "kind": str(doc.kind), "version": doc.version, "status": str(doc.status),
                "follow_ups": len(doc.follow_ups),
            }

    @mcp.tool()
    async def submit_plan(key: str, markdown: str, steps: list[dict[str, Any]]) -> dict[str, Any]:
        """Submit your plan (markdown) with 1-50 steps, each {title, detail}, for a human's approval."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "submit_plan", write=True)
            doc = await _submit(db, user, task, DocKind.plan, markdown, steps)
            return {"kind": str(doc.kind), "version": doc.version, "status": str(doc.status)}

    @mcp.tool()
    async def complete_step(
        key: str, step: int, summary: str, tests_passed: bool, test_command: str | None = None
    ) -> dict[str, Any]:
        """Report the current plan step done: a summary (at most 2,000 characters), whether its tests pass, and
        the test command you ran."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "complete_step", write=True)
            if current_run.get() is not None:
                run = await live_run(db, task)
                await build.complete_step(db, run, step, summary, tests_passed, test_command)
            else:
                wf = await engine.lock_connect_only(db, user, task)
                await build.complete_step_connect_only(db, wf, task, step, summary, tests_passed, test_command)
            return {"step": step, "tests_passed": tests_passed}

    @mcp.tool()
    async def submit_review(key: str, verdict: str, findings: list[dict[str, Any]]) -> dict[str, Any]:
        """Give your review verdict (approved or changes_requested) with up to 50 findings, each {severity
        (critical, important or minor), file, line, summary}."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "submit_review", write=True)
            review = await build.submit_review(db, await live_run(db, task), verdict, findings)
            return {"review_id": str(review.id), "verdict": str(review.verdict), "round": review.round}

    @mcp.tool()
    async def report_finish(
        key: str, outcome: str, branch: str, tests_passed: bool, pr_url: str | None = None,
        back_merge_branch: str | None = None, back_merge_pr_url: str | None = None, failures: Any = None,
        failing_total: Any = None,
    ) -> dict[str, Any]:
        """Report how you finished: `outcome` is merged_local, pr_opened or branch_kept (as the finishing option
        says), the branch, the pull request URL for pr_opened, and whether the tests pass. When your prompt names
        a "Back-merge into" branch (and the option is not keep_branch), also report the back-merge: its branch,
        and for a pull request its URL. With tests_passed=false, `failures` lists the failing tests as for
        report_test_failures."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "report_finish", write=True)
            await finish.report_finish(db, await live_run(db, task), outcome, branch, pr_url, tests_passed,
                                       back_merge_branch, back_merge_pr_url, failures, failing_total)
            return {"outcome": outcome, "branch": branch, "tests_passed": tests_passed,
                    "back_merge_branch": back_merge_branch, "back_merge_pr_url": back_merge_pr_url}

    @mcp.tool()
    async def report_test_failures(key: str, failures: Any, diagnosis: str, failing_total: Any = None) -> dict:
        """Report the failing tests a person must decide on, instead of delivering. `failures`: 1 to 20 {name (at
        most 300 characters), kind: new, base (also fails on the start commit) or flaky}; `diagnosis`: what failed
        and why (at most 2,000 characters); `failing_total` when more tests fail than you list. Then end your
        turn."""
        async with tool_session() as (db, user):
            task = await _task(db, user, key, "report_test_failures", write=True)
            await finish.report_test_failures(db, await live_run(db, task), failures, diagnosis, failing_total)
            return {"failures": len(failures), "failing_total": failing_total}

    @mcp.tool()
    async def report_pr_fix(key: str, summary: str, tests_passed: bool) -> dict[str, Any]:
        """Report a fix round on the pull request, after pushing to the same branch: a short summary of what you
        changed (and what you declined), and whether the full test suite passed."""
        from app.git import send_back  # local: the git modules import the workflow

        async with tool_session() as (db, user):
            task = await _task(db, user, key, "report_pr_fix", write=True)
            await send_back.report_fix(db, await live_run(db, task), summary, tests_passed)
            return {"summary": summary, "tests_passed": tests_passed}

    @mcp.tool()
    async def submit_pr_review(
        key: str, verdict: str, summary: str, findings: list[dict[str, Any]] | None = None, merged: bool = False,
        merge_error: str | None = None, merge_blocked_by: str | None = None,
    ) -> dict[str, Any]:
        """Report your review of the pull request, after posting it on the host: `verdict` approved or
        changes_requested, a short summary, up to 50 findings {severity (critical, important or minor), file, line,
        summary}, and for an approval whether you merged it (`merged`, with `merge_error` when the host refused and
        `merge_blocked_by`: conflict, checks, protection or other)."""
        from app.git import agent_review  # local: the git modules import the workflow

        async with tool_session() as (db, user):
            task = await _task(db, user, key, "submit_pr_review", write=True)
            await agent_review.report(db, await live_run(db, task), verdict, summary, findings or [], merged, merge_error,
                                      merge_blocked_by=merge_blocked_by)
            return {"verdict": verdict, "merged": merged and verdict == "approved"}


async def _record_target(db: AsyncSession, user: User, task: Task) -> tuple[AgentRun | None, TaskWorkflow]:
    """The run (locked, still running) for a run token; for a personal token, the connect-only workflow, which
    must be in Build."""
    if current_run.get() is not None:
        run = await live_run(db, task)
        wf = await db.get(TaskWorkflow, task.id)
        if wf is None:
            raise HTTPException(status.HTTP_409_CONFLICT, "workflow_not_active")
        return run, wf
    wf = await engine.lock_connect_only(db, user, task)
    if wf.stage != Stage.build or wf.status == WorkflowStatus.finished:
        raise HTTPException(status.HTTP_409_CONFLICT, "wrong_stage")
    return None, wf


async def _submit(
    db: AsyncSession, user: User, task: Task, kind: DocKind, markdown: str, steps: list[dict] | None,
    follow_ups: list[dict] | None = None,
) -> WorkflowDocument:
    if current_run.get() is not None:
        return await documents.submit(db, await live_run(db, task), task, kind, markdown, steps, follow_ups)
    wf = await engine.lock_connect_only(db, user, task)
    return await documents.submit_connect_only(db, wf, task, kind, markdown, steps, follow_ups)
