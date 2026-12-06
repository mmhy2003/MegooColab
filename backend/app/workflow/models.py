import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    false,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableDict, MutableList
from sqlalchemy.orm import Mapped, mapped_column, validates

from app.core.db import Base, IdMixin


class Stage(StrEnum):
    brainstorm = "brainstorm"
    design = "design"
    plan = "plan"
    build = "build"
    review = "review"
    done = "done"


class WorkflowStatus(StrEnum):
    idle = "idle"
    running = "running"
    waiting_human = "waiting_human"
    paused = "paused"
    finished = "finished"


class Needs(StrEnum):
    question = "question"
    design_approval = "design_approval"
    plan_approval = "plan_approval"
    escalation = "escalation"
    human_code_review = "human_code_review"
    # an agent reviewed and merged the pull request: MegooColab waits to see the merge on the host, asking nobody
    merge_confirmation = "merge_confirmation"
    reply = "reply"  # a freestyle chat: the agent answered and waits for the person's next message
    project_answer = "project_answer"  # the agent waits for another project's answer to a question it asked


# the waits for the pull request's merge: every logic check treats them alike; only Needs you, the waiting counts,
# notifications and the labels tell them apart
MERGE_WAITS = frozenset({Needs.human_code_review, Needs.merge_confirmation})
# waits that ask nobody: not a Needs you item, not in the waiting counts
QUIET_NEEDS = frozenset({Needs.merge_confirmation, Needs.reply, Needs.project_answer})


class Driver(StrEnum):
    runner = "runner"
    connect_only = "connect_only"
    manual = "manual"


class Enforcement(StrEnum):
    enforced = "enforced"
    partially_enforced = "partially_enforced"
    unenforced = "unenforced"


class RunRole(StrEnum):
    brainstorm = "brainstorm"
    plan = "plan"
    implement = "implement"
    step_review = "step_review"
    step_fix = "step_fix"
    final_review = "final_review"
    final_fix = "final_fix"
    finish = "finish"
    pr_fix = "pr_fix"  # changes requested on the pull request (piece 3): fix, push to the same branch
    pr_review = "pr_review"  # an agent reviews the pull request on the host and merges it (piece 4)
    freestyle = "freestyle"  # one turn of a freestyle chat: do what the person asks, then reply


class FinishingOption(StrEnum):
    merge_local = "merge_local"
    pull_request = "pull_request"
    keep_branch = "keep_branch"


class DocKind(StrEnum):
    design = "design"
    plan = "plan"


class DocStatus(StrEnum):
    submitted = "submitted"
    approved = "approved"
    rejected = "rejected"
    superseded = "superseded"


class QuestionStatus(StrEnum):
    open = "open"
    answered = "answered"
    withdrawn = "withdrawn"


class ReviewScope(StrEnum):
    step = "step"
    final = "final"


class Verdict(StrEnum):
    approved = "approved"
    changes_requested = "changes_requested"


def _created_at() -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), server_default=func.now())


class TaskWorkflow(Base):
    __tablename__ = "task_workflows"

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), primary_key=True)
    driver: Mapped[Driver] = mapped_column(String(20), default=Driver.runner)
    stage: Mapped[Stage] = mapped_column(String(20), default=Stage.brainstorm)
    status: Mapped[WorkflowStatus] = mapped_column(String(20), default=WorkflowStatus.idle)
    needs: Mapped[Needs | None] = mapped_column(String(30))
    enforcement: Mapped[Enforcement] = mapped_column(String(30), default=Enforcement.enforced)
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    current_step: Mapped[int | None]
    review_round: Mapped[int] = mapped_column(default=0)
    failures: Mapped[int] = mapped_column(default=0)
    nudged: Mapped[bool] = mapped_column(default=False)
    escalation_reason: Mapped[str | None] = mapped_column(String(100))
    finishing_override: Mapped[FinishingOption | None] = mapped_column(String(20))
    branch: Mapped[str | None] = mapped_column(String(300))
    pr_url: Mapped[str | None] = mapped_column(String(1000))
    finish_outcome: Mapped[str | None] = mapped_column(String(100))
    # a production fix's second delivery: the back-merge branch and its pull request, as the finish run reported
    back_merge_branch: Mapped[str | None] = mapped_column(String(300))
    back_merge_pr_url: Mapped[str | None] = mapped_column(String(1000))
    # frozen when the Done stage begins: was human code review required (WF-6a)? None before that
    finish_requires_human_review: Mapped[bool | None]
    # frozen with it: who reviews the pull request (piece 4: none, human or agent)
    finish_pr_review: Mapped[str | None] = mapped_column(String(10))
    # frozen with them (MC-97): known failing tests (start commit, flaky) don't stop the finish. None before Done
    finish_tolerates_known: Mapped[bool | None]
    # frozen when Build begins (MC-99): step 1 records a test baseline. None before that, and for connect-only
    build_records_baseline: Mapped[bool | None]
    # the finish run's failing tests (MC-97): {failures, failing_total, diagnosis, delivered, settled, accepted_by,
    # accepted_at, accepted, fix_round (the running fix round, MC-98), fix_base (the commit its fix started from)};
    # None until a finish reports failing tests, cleared when Done begins and on Retry
    finish_tests: Mapped[dict | None] = mapped_column(JSONB)
    # fix rounds on the tests that failed at finish (MC-98), used since the whole-branch review began
    finish_fix_rounds: Mapped[int] = mapped_column(default=0, server_default="0")
    # changes requested on the pull request (piece 3): fix rounds used on `pr_fix_pr_url`, and what asked last
    pr_fix_rounds: Mapped[int] = mapped_column(default=0, server_default="0")
    pr_fix_pr_url: Mapped[str | None] = mapped_column(String(1000))
    pr_fix_trigger: Mapped[dict | None] = mapped_column(JSONB)
    # role-or-"implement:<n>" -> ACP session id
    sessions: Mapped[dict] = mapped_column(MutableDict.as_mutable(JSONB), default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # when the current wait for a person began (set by engine.wait_for); None while not waiting
    waiting_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    @validates("status")
    def _leaving_a_wait_clears_waiting_since(self, _key: str, value: WorkflowStatus) -> WorkflowStatus:
        if value != WorkflowStatus.waiting_human:
            self.waiting_since = None
        return value


class WorkflowDocument(IdMixin, Base):
    __tablename__ = "workflow_documents"
    __table_args__ = (UniqueConstraint("task_id", "kind", "version"),)

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    kind: Mapped[DocKind] = mapped_column(String(20))
    version: Mapped[int]
    body_md: Mapped[str] = mapped_column(Text)
    # [{title, detail, subtask_id}] for plans
    steps: Mapped[list | None] = mapped_column(MutableList.as_mutable(JSONB))
    status: Mapped[DocStatus] = mapped_column(String(20), default=DocStatus.submitted)
    # designs: ids of the mockups whose choice a human picked while answering (WF-6d)
    attached_mockup_ids: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    # designs: the task's newest mockup when the design was submitted (approving the design approves it)
    mockup_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_mockups.id", ondelete="SET NULL"))
    # designs: follow-up tasks for later phases, [{title, type, description_md, task_id}]; task_id is set when
    # approval creates the task (MC-81)
    follow_ups: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    # designs: the scope note this version's approval wrote into the task's description (MC-81)
    scope_note: Mapped[str | None] = mapped_column(Text)
    submitted_run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    decided_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    decision_comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class Mockup(IdMixin, Base):
    __tablename__ = "workflow_mockups"
    __table_args__ = (UniqueConstraint("task_id", "version"),)

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    version: Mapped[int]  # per task, starting at 1
    title: Mapped[str] = mapped_column(String(200))
    html: Mapped[str] = mapped_column(Text)
    choices: Mapped[list] = mapped_column(MutableList.as_mutable(JSONB), default=list)  # list of ids
    created_at: Mapped[datetime] = _created_at()


class WorkflowQuestion(IdMixin, Base):
    __tablename__ = "workflow_questions"

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    stage: Mapped[Stage] = mapped_column(String(20))
    body: Mapped[str] = mapped_column(Text)
    choices: Mapped[list] = mapped_column(MutableList.as_mutable(JSONB), default=list)
    mockup_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("workflow_mockups.id", ondelete="SET NULL"))
    # MC-172: an A2UI v1.0 createSurface message (app.a2ui.service.wrap); a question has choices or a form
    form: Mapped[dict | None] = mapped_column(JSONB)
    status: Mapped[QuestionStatus] = mapped_column(String(20), default=QuestionStatus.open)
    answered_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    answer_choice: Mapped[str | None] = mapped_column(String(40))
    answer_text: Mapped[str | None] = mapped_column(Text)
    answer_data: Mapped[dict | None] = mapped_column(JSONB)  # the form's data model, when answered with the form
    created_at: Mapped[datetime] = _created_at()
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # when the answer was sent to the agent's session; null while an answer waits for the run to end or a resume
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class StepReview(IdMixin, Base):
    __tablename__ = "workflow_step_reviews"

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("agent_runs.id", ondelete="CASCADE"))
    scope: Mapped[ReviewScope] = mapped_column(String(10))
    step: Mapped[int | None]
    round: Mapped[int]
    verdict: Mapped[Verdict] = mapped_column(String(20))
    findings: Mapped[list] = mapped_column(MutableList.as_mutable(JSONB), default=list)
    created_at: Mapped[datetime] = _created_at()


class MethodologyVersion(IdMixin, Base):
    __tablename__ = "methodology_versions"
    __table_args__ = (UniqueConstraint("key", "version"),)

    key: Mapped[str] = mapped_column(String(40))
    version: Mapped[int]
    body_md: Mapped[str] = mapped_column(Text)
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = _created_at()


class WorkflowDecision(IdMixin, Base):
    """A decision an agent made on its own during a run (the plan said X, I did Y), shown on the task."""

    __tablename__ = "workflow_decisions"

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    # connect-only: the person whose personal-token agent posted it (no run, no agent row)
    posted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    stage: Mapped[Stage] = mapped_column(String(20))
    step: Mapped[int | None]
    decision: Mapped[str] = mapped_column(Text)
    reason: Mapped[str] = mapped_column(Text)
    cost_if_wrong: Mapped[str] = mapped_column(Text)
    plan_said: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = _created_at()


class WorkflowTestRun(IdMixin, Base):
    """A test run an agent reported: the command, its counts and failing test names, never its output (NFR-2)."""

    __tablename__ = "workflow_test_runs"

    task_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tasks.id", ondelete="CASCADE"))
    run_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agent_runs.id", ondelete="SET NULL"))
    agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    posted_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    stage: Mapped[Stage] = mapped_column(String(20))
    step: Mapped[int | None]
    command: Mapped[str] = mapped_column(String(200))
    passed: Mapped[bool]
    total: Mapped[int | None]
    failed: Mapped[int | None]
    skipped: Mapped[int | None]
    failing: Mapped[list] = mapped_column(MutableList.as_mutable(JSONB), default=list)
    # run on the commit the task branch started from
    on_base: Mapped[bool] = mapped_column(default=False, server_default=false())
    # the task's test baseline: the full suite before step 1 changed anything (MC-99)
    baseline: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = _created_at()


class AutoStartState(StrEnum):
    waiting_merge = "waiting_merge"  # finished, its pull request not merged yet
    pending = "pending"  # the API's auto-start loop runs the rule for it
    done = "done"
    failed = "failed"  # the rule raised: logged, never retried


class AutoStartRequest(Base):
    """MC-307: run the auto-start rule once for this finished task (app/workflow/auto_start.py)."""

    __tablename__ = "auto_start_requests"
    __table_args__ = (
        Index("ix_auto_start_requests_pending", "created_at", postgresql_where=text("state = 'pending'")),
    )

    task_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tasks.id", ondelete="CASCADE", name="fk_auto_start_requests_task_id_tasks"), primary_key=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE", name="fk_auto_start_requests_project_id_projects"), index=True
    )
    state: Mapped[AutoStartState] = mapped_column(String(20))
    created_at: Mapped[datetime] = _created_at()
    handled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


Index("ix_workflow_decisions_task_stage_step", WorkflowDecision.task_id, WorkflowDecision.stage, WorkflowDecision.step)
Index("ix_workflow_test_runs_task_stage_step", WorkflowTestRun.task_id, WorkflowTestRun.stage, WorkflowTestRun.step)
