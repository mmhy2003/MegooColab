import uuid
from datetime import datetime
from typing import Any

from fastapi import APIRouter, HTTPException, Response, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.agents.models import Agent
from app.audit import service as audit
from app.auth.deps import AdminUser, AuthedUser
from app.auth.models import User
from app.core.db import DbSession
from app.core.text import NoNulStr
from app.images.support import task_takes_images
from app.kb import filing
from app.projects.access import get_project_for
from app.projects.models import Project
from app.tasks.models import Task
from app.tasks.service import get_task_for, pull_requests_of
from app.workflow import documents, engine, finish, follow_ups, known_bugs, methodology, questions, records
from app.workflow.models import (
    DocKind,
    DocStatus,
    Driver,
    Enforcement,
    MethodologyVersion,
    Mockup,
    QuestionStatus,
    RunRole,
    Stage,
    StepReview,
    TaskWorkflow,
    WorkflowDocument,
    WorkflowQuestion,
    WorkflowStatus,
)
from app.workflow.schemas import (
    DocumentDecisionIn,
    DocumentInfo,
    DocumentOut,
    EscalationDecisionIn,
    FinishFailureOut,
    FinishingIn,
    FinishTestsOut,
    HumanReviewIn,
    KnownBugOut,
    KnownFailureBugIn,
    ManualWorkflowIn,
    ProjectWaitOut,
    RecordsOut,
    ReviewOut,
    WorkflowDocumentBrief,
    WorkflowOut,
    WorkflowStepOut,
)

router = APIRouter(tags=["workflow"])


class MethodologyOut(BaseModel):
    key: str
    # a workflow stage, or the group of a text outside the workflow ("kb")
    stage: str
    version: int
    body_md: str
    updated_at: datetime
    updated_by: uuid.UUID | None


class MethodologyVersionInfo(BaseModel):
    version: int
    created_at: datetime
    created_by: uuid.UUID | None


class MethodologyVersionOut(MethodologyVersionInfo):
    key: str
    body_md: str


class MethodologyIn(BaseModel):
    body_md: NoNulStr = Field(min_length=1, max_length=50_000)
    # the version the editor loaded; a different current version means someone saved in between
    base_version: int | None = None


def _out(row: MethodologyVersion) -> MethodologyOut:
    return MethodologyOut(
        key=row.key, stage=methodology.GROUP_OF[row.key], version=row.version,
        body_md=row.body_md, updated_at=row.created_at, updated_by=row.created_by,
    )


def _known(key: str) -> None:
    if key not in methodology.GROUP_OF:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "methodology_not_found")


@router.get("/api/methodology")
async def list_methodology(user: AuthedUser, db: DbSession) -> list[MethodologyOut]:
    return [_out(row) for row in await methodology.current_all(db)]


@router.get("/api/methodology/{key}/versions")
async def list_versions(key: str, user: AuthedUser, db: DbSession) -> list[MethodologyVersionInfo]:
    _known(key)
    rows = (
        await db.execute(
            select(MethodologyVersion).where(MethodologyVersion.key == key).order_by(MethodologyVersion.version.desc())
        )
    ).scalars()
    return [MethodologyVersionInfo(version=r.version, created_at=r.created_at, created_by=r.created_by) for r in rows]


@router.get("/api/methodology/{key}/versions/{v}")
async def get_version(key: str, v: int, user: AuthedUser, db: DbSession) -> MethodologyVersionOut:
    _known(key)
    row = (
        await db.execute(
            select(MethodologyVersion).where(MethodologyVersion.key == key, MethodologyVersion.version == v)
        )
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "methodology_not_found")
    return MethodologyVersionOut(
        version=row.version, created_at=row.created_at, created_by=row.created_by, key=row.key, body_md=row.body_md
    )


@router.put("/api/methodology/{key}")
async def update_methodology(key: str, body: MethodologyIn, user: AdminUser, db: DbSession) -> MethodologyOut:
    _known(key)
    try:
        prev = await methodology.current(db, key)
        n = prev.version + 1
    except LookupError:
        n = 1
    if body.base_version is not None and body.base_version != n - 1:
        raise HTTPException(status.HTTP_409_CONFLICT, "methodology_conflict")
    row = MethodologyVersion(key=key, version=n, body_md=body.body_md, created_by=user.id)
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:
        raise HTTPException(status.HTTP_409_CONFLICT, "methodology_conflict")
    await audit.record(
        db, "methodology.updated", actor_id=user.id, target_type="methodology", target_id=row.id,
        data={"key": key, "version": n},
    )
    await db.refresh(row)
    return _out(row)


# ---- task workflows (WF-1..WF-11) ----------------------------------------------------------

_STEP_RUN_STATE = {RunRole.implement: "running", RunRole.step_fix: "running", RunRole.step_review: "in_review"}


async def workflow_out(db, task: Task, viewer: User | None = None) -> WorkflowOut:
    wf = (
        await db.execute(
            select(TaskWorkflow).where(TaskWorkflow.task_id == task.id).execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if wf is None:  # never started: shown as an idle runner workflow at brainstorm
        wf = TaskWorkflow(
            task_id=task.id, driver=Driver.runner, stage=Stage.brainstorm, status=WorkflowStatus.idle,
            enforcement=Enforcement.enforced,
        )
    project = await db.get(Project, task.project_id)
    finishing = engine.finishing_option(project, wf)
    docs = (
        await db.execute(
            select(WorkflowDocument)
            .where(WorkflowDocument.task_id == task.id)
            .order_by(WorkflowDocument.kind, WorkflowDocument.version)
        )
    ).scalars().all()
    plan = next(
        (d for d in reversed(docs) if d.kind == DocKind.plan and d.status == DocStatus.approved), None
    )
    open_question_id = await db.scalar(
        select(WorkflowQuestion.id)
        .where(WorkflowQuestion.task_id == task.id, WorkflowQuestion.status == QuestionStatus.open)
        .order_by(WorkflowQuestion.created_at.desc())
        .limit(1)
    )
    active = await engine.active_run(db, task.id)
    viewer_can_act = False
    can_set_manual = False
    if viewer is not None:
        viewer_manages = await engine.manages(db, viewer, project)
        can_set_manual = (
            task.assignee_agent_id is None
            and (task.assignee_user_id == viewer.id or viewer_manages)
            and wf.status not in engine.ACTIVE
        )
        agent_id = task.assignee_agent_id or wf.agent_id
        owner_id = await db.scalar(select(Agent.owner_id).where(Agent.id == agent_id)) if agent_id else None
        viewer_can_act = engine.can_act(viewer, task, wf, viewer_manages, owner_id)
    steps = []
    for n, step in enumerate((plan.steps or []) if plan else [], start=1):
        if wf.status == WorkflowStatus.finished or wf.stage in (Stage.review, Stage.done):
            state = "done"
        elif wf.stage != Stage.build or wf.current_step is None or n > wf.current_step:
            state = "pending"
        elif n < wf.current_step:
            state = "done"
        elif active is not None and active.step == n and active.workflow_role:
            state = _STEP_RUN_STATE.get(RunRole(active.workflow_role), "pending")
        else:
            state = "pending"
        steps.append(WorkflowStepOut(n=n, title=step.get("title", ""), state=state))
    return WorkflowOut(
        pr_fix_rounds=wf.pr_fix_rounds or 0,  # an unsaved (never started) workflow has no default yet
        pr_fix_trigger=wf.pr_fix_trigger,
        finish_fix_rounds=wf.finish_fix_rounds or 0,  # an unsaved workflow has no default yet, as pr_fix_rounds
        finish_fix_max=finish.MAX_FINISH_FIX_ROUNDS,
        takes_images=await task_takes_images(db, task),
        kb_documents=await filing.kb_documents(db, task.id),
        driver=wf.driver,
        stage=wf.stage,
        status=wf.status,
        needs=wf.needs,
        enforcement=wf.enforcement,
        current_step=wf.current_step,
        steps_total=len(plan.steps or []) if plan else None,
        escalation_reason=wf.escalation_reason,
        can_act=viewer_can_act,
        finishing_option=finishing,
        finishing_forced=engine.requires_human_review(project, wf),
        can_set_manual=can_set_manual,
        branch=wf.branch,
        pr_url=wf.pr_url,
        pull_request=(await pull_requests_of(db, [task.id])).get(task.id),
        back_merge_branch=wf.back_merge_branch,
        back_merge_pr_url=wf.back_merge_pr_url,
        back_merge_pull_request=(await pull_requests_of(db, [task.id], "back_merge")).get(task.id),
        finish_outcome=wf.finish_outcome,
        finish_tests=await _finish_tests(db, project, wf.finish_tests),
        branch_from=task.branch_from,
        start_branch=task.start_branch,
        back_merge_into=task.back_merge_into,
        documents=[WorkflowDocumentBrief(kind=d.kind, version=d.version, status=d.status) for d in docs],
        open_question_id=open_question_id,
        project_waits=await _project_waits(db, task, viewer),
        steps=steps,
    )


async def _finish_tests(db, project: Project, ft: dict | None) -> FinishTestsOut | None:
    if not ft:
        return None
    accepted_by = None
    if ft.get("accepted_by"):
        user = await db.get(User, uuid.UUID(ft["accepted_by"]))
        accepted_by = user.name if user else None  # None when the person is gone
    failures = ft.get("failures") or []
    bugs = await known_bugs.open_bugs(db, project.id, {known_bugs.test_key(f["name"]) for f in failures
                                                       if f.get("kind") in known_bugs.OFFERED})

    def row(f: dict) -> FinishFailureOut:
        b = bugs.get(known_bugs.test_key(f["name"])) if f.get("kind") in known_bugs.OFFERED else None
        return FinishFailureOut(name=f["name"], kind=f["kind"],
                                bug=KnownBugOut(key=f"{project.key}-{b.number}", title=b.title) if b else None)

    return FinishTestsOut(
        failures=[row(f) for f in failures], failing_total=ft.get("failing_total"), diagnosis=ft.get("diagnosis"),
        delivered=bool(ft.get("delivered")), settled=ft.get("settled"), accepted_by=accepted_by,
        fix_round=ft.get("fix_round"),
    )


async def _project_waits(db, task: Task, viewer) -> list[ProjectWaitOut]:
    from app.a2a import routing, service as a2a, waits  # local: the a2a modules import the workflow
    from app.a2a.models import QuestionStatus

    out = []
    for q in await waits.open_waits(db, task.id):
        project = await db.get(Project, q.target_project_id)
        reason = await a2a.human_reason(db, q)
        waiting_for = None
        if q.status == QuestionStatus.queued and q.prefer_only and q.prefer_agent_id:
            agent = await db.get(Agent, q.prefer_agent_id)
            waiting_for = agent.name if agent else None
        may = viewer is not None and await a2a.may_resend(db, viewer, q)
        out.append(ProjectWaitOut(
            question_id=q.id, ref=a2a.ref_of(project, q), project_key=project.key, title=q.title, status=q.status,
            can_answer=viewer is not None and await a2a.can_answer_question(db, viewer, q),
            can_withdraw=viewer is not None and await a2a.may_withdraw(db, viewer, q),
            reason=reason.short if reason else None, waiting_for=waiting_for,
            can_retry=may and q.status == QuestionStatus.needs_human,
            can_assign=may and q.status in (QuestionStatus.needs_human, QuestionStatus.queued),
            resends_left=max(0, routing.RESEND_LIMIT - q.resends),
        ))
    return out


@router.get("/api/tasks/{key}/workflow")
async def get_workflow(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/start")
async def start_workflow(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await engine.start(db, user, task)
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/pause")
async def pause_workflow(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await engine.pause(db, user, task)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/project-waits/go-on")
async def go_on_without_answers(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    """The agent picks up again now, without the other projects' answers it waits for."""
    from app.a2a import waits  # local: the a2a modules import the workflow

    task, _ = await get_task_for(db, user, key, write=True)
    await waits.go_on_without(db, user, task)
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/resume")
async def resume_workflow(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await engine.resume(db, user, task)
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/escalation")
async def decide_escalation(key: str, body: EscalationDecisionIn, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await engine.decide_escalation(db, user, task, body.action)
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/known-failures/bug")
async def create_known_failure_bug(key: str, body: KnownFailureBugIn, user: AuthedUser, db: DbSession) -> WorkflowOut:
    """MC-100: a bug task for a known failing test of the finish, unless the project has an open one already."""
    task, project = await get_task_for(db, user, key, write=True)
    await known_bugs.create(db, user, project, task, body.name)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/human-review")
async def approve_human_review(key: str, body: HumanReviewIn, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await finish.approve_human_review(db, user, task)
    return await workflow_out(db, task, user)


@router.post("/api/tasks/{key}/workflow/send-back/cancel")
async def cancel_send_back(key: str, user: AuthedUser, db: DbSession) -> WorkflowOut:
    """Don't send back: stop the fix run a review on the pull request started, and wait for the merge again."""
    from app.git import send_back  # local: the git modules import the workflow

    task, _ = await get_task_for(db, user, key, write=True)
    await send_back.cancel(db, user, task)
    return await workflow_out(db, task, user)


@router.put("/api/tasks/{key}/workflow/finishing")
async def set_finishing(key: str, body: FinishingIn, user: AuthedUser, db: DbSession) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await finish.set_finishing(db, user, task, body.option)
    return await workflow_out(db, task, user)


@router.patch("/api/tasks/{key}/workflow")
async def set_manual_workflow(key: str, body: ManualWorkflowIn, user: AuthedUser, db: DbSession) -> WorkflowOut:
    """WF-11: a human's checklist on their own (or an unassigned) task."""
    task, _ = await get_task_for(db, user, key, write=True)
    await engine.set_manual(db, user, task, body.stage)
    return await workflow_out(db, task, user)


# ---- questions and mockups (WF-6, WF-6d) ------------------------------------------------------------


class AnswerIn(BaseModel):
    choice: NoNulStr | None = None
    text: NoNulStr | None = None
    image_ids: list[uuid.UUID] = Field(default=[], max_length=6)  # unsent images (POST /api/images) it sends
    data: dict[str, Any] | None = None  # a form question's answer (MC-172)


class MockupOut(BaseModel):
    id: uuid.UUID
    version: int
    title: str
    choices: list[str]
    created_at: datetime
    from_question: bool = False  # sent with an ask_human question (MC-290)


MOCKUP_HEADERS = {
    "Content-Security-Policy": (
        "sandbox allow-scripts; default-src 'none'; script-src 'unsafe-inline'; "
        "style-src 'unsafe-inline' https://fonts.googleapis.com; font-src https://fonts.gstatic.com; "
        "img-src data: blob:; connect-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "private, no-store",
}


@router.post("/api/tasks/{key}/questions/{question_id}/answer")
async def answer_question(
    key: str, question_id: uuid.UUID, body: AnswerIn, user: AuthedUser, db: DbSession
) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await questions.answer(db, user, task, question_id, body.choice, body.text, body.image_ids, data=body.data)
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)


@router.get("/api/tasks/{key}/mockups")
async def list_mockups(key: str, user: AuthedUser, db: DbSession) -> list[MockupOut]:
    task, _ = await get_task_for(db, user, key)
    rows = (await db.execute(select(Mockup).where(Mockup.task_id == task.id).order_by(Mockup.version))).scalars()
    asked = set(
        (
            await db.execute(
                select(WorkflowQuestion.mockup_id).where(
                    WorkflowQuestion.task_id == task.id, WorkflowQuestion.mockup_id.is_not(None)
                )
            )
        ).scalars()
    )
    return [
        MockupOut(
            id=m.id,
            version=m.version,
            title=m.title,
            choices=list(m.choices or []),
            created_at=m.created_at,
            from_question=m.id in asked,
        )
        for m in rows
    ]


@router.get("/api/tasks/{key}/records")
async def list_records(key: str, user: AuthedUser, db: DbSession) -> RecordsOut:
    """The agent's own decisions and its recorded test runs (Plan 8), oldest first."""
    task, _ = await get_task_for(db, user, key)
    return await records.task_records(db, task.id)


@router.get("/api/tasks/{key}/reviews/{review_id}")
async def get_review(key: str, review_id: uuid.UUID, user: AuthedUser, db: DbSession) -> ReviewOut:
    task, _ = await get_task_for(db, user, key)
    review = await db.get(StepReview, review_id)
    if review is None or review.task_id != task.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    return ReviewOut(
        scope=review.scope, step=review.step, round=review.round, verdict=review.verdict,
        findings=list(review.findings or []),
    )


@router.get("/api/mockups/{mockup_id}/view")
async def view_mockup(mockup_id: uuid.UUID, user: AuthedUser, db: DbSession) -> Response:
    mockup = await db.get(Mockup, mockup_id)
    if mockup is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    task = await db.get(Task, mockup.task_id)
    if task is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "not_found")
    await get_project_for(db, user, str(task.project_id))
    return Response(
        questions.mockup_page(mockup.html), media_type="text/html; charset=utf-8", headers=MOCKUP_HEADERS
    )


# ---- design and plan documents (WF-5, WF-7, WF-9) ---------------------------------------------------------


def _doc_info(d: WorkflowDocument) -> DocumentInfo:
    return DocumentInfo(
        kind=d.kind, version=d.version, status=d.status, created_at=d.created_at, decided_by=d.decided_by,
        decision_comment=d.decision_comment, mockup_id=d.mockup_id, follow_up_count=len(d.follow_ups or []),
    )


@router.get("/api/tasks/{key}/documents")
async def list_documents(key: str, user: AuthedUser, db: DbSession) -> list[DocumentInfo]:
    task, _ = await get_task_for(db, user, key)
    rows = (
        await db.execute(
            select(WorkflowDocument)
            .where(WorkflowDocument.task_id == task.id)
            .order_by(WorkflowDocument.kind, WorkflowDocument.version)
        )
    ).scalars()
    return [_doc_info(d) for d in rows]


@router.get("/api/tasks/{key}/documents/{kind}/{version}")
async def get_document(key: str, kind: DocKind, version: int, user: AuthedUser, db: DbSession) -> DocumentOut:
    task, project = await get_task_for(db, user, key)
    d = (
        await db.execute(
            select(WorkflowDocument).where(
                WorkflowDocument.task_id == task.id, WorkflowDocument.kind == kind, WorkflowDocument.version == version
            )
        )
    ).scalar_one_or_none()
    if d is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "document_not_found")
    earlier = await follow_ups.earlier(db, task, d) if d.kind == DocKind.design else []
    return DocumentOut(
        **_doc_info(d).model_dump(), body_md=d.body_md, steps=d.steps, attached_mockup_ids=d.attached_mockup_ids or [],
        follow_ups=await follow_ups.entries_out(db, project.key, d),
        earlier_follow_ups=[{"key": f"{project.key}-{t.number}", "title": t.title} for t in earlier],
        creates_in=await follow_ups.creates_in(db, task, d),
    )


@router.post("/api/tasks/{key}/documents/{kind}/{version}/decision")
async def decide_document(
    key: str, kind: DocKind, version: int, body: DocumentDecisionIn, user: AuthedUser, db: DbSession
) -> WorkflowOut:
    task, _ = await get_task_for(db, user, key, write=True)
    await documents.decide(db, user, task, kind, version, body.approve, body.comment,
                           [] if body.approve else body.image_ids,
                           follow_ups=None if body.follow_ups is None else [f.model_dump() for f in body.follow_ups])
    await engine.dispatch_queued(db)
    return await workflow_out(db, task, user)
