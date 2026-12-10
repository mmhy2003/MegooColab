"""The project brief (MC-344): one short summary that brings an IDE agent up to date on a project. No AI call: it
reads the description, the projects it depends on, the KB, the memory, the approved designs and plans and the
repositories, then fits the result within BRIEF_LIMIT characters of JSON."""

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.models import User
from app.core.config import get_settings
from app.git.providers import strip_credentials
from app.kb import access as kb_access
from app.kb import service as kb_service
from app.kb.models import KbDocument, KbFiling
from app.memory.access import readable_scopes
from app.memory.models import ConclusionStatus, MemCard, MemConclusion, MemEntity, ScopeKind
from app.projects.models import Project, ProjectRepository, ProjectStatus
from app.projects.service import dependencies
from app.tasks.models import Task
from app.workflow.models import DocStatus, WorkflowDocument

BRIEF_LIMIT = 12_000
DESCRIPTION_CHARS, DEP_DESCRIPTION_CHARS, EXCERPT_CHARS, CARD_CHARS = 1000, 200, 300, 2500
KB_DOCS, CONCLUSIONS, DOCUMENTS = 10, 10, 8

# cut from the end of the latest list first, so the earlier sections survive
_LISTS = ("repositories", "designs_and_plans", "memory.conclusions", "kb.documents", "depends_on")
_TEXTS = ("memory.summary", "project.description")


async def project_brief(db: AsyncSession, user: User, project: Project) -> dict[str, Any]:
    public = get_settings().public_url.rstrip("/")
    out: dict[str, Any] = {
        "project": {"key": project.key, "name": project.name,
                    "description": (project.description or "")[:DESCRIPTION_CHARS]},
        "depends_on": [
            {"key": p.key, "name": p.name, "description": (p.description or "")[:DEP_DESCRIPTION_CHARS]}
            for p in await dependencies(db, project.id) if p.status != ProjectStatus.archived
        ],
        "kb": await _kb(db, user, project, public),
        "memory": await _memory(db, user, project),
        "designs_and_plans": await _designs_and_plans(db, project, public),
        "repositories": [
            {"name": r.name, "url": strip_credentials(r.url)}
            for r in (await db.execute(
                select(ProjectRepository).where(ProjectRepository.project_id == project.id)
                .order_by(ProjectRepository.name, ProjectRepository.created_at)
            )).scalars()
        ],
        "truncated": [],
    }
    return _fit(out)


async def _kb(db: AsyncSession, user: User, project: Project, public: str) -> dict[str, Any]:
    space = await kb_access.space_for_project(db, project.id)
    docs: list[KbDocument] = []
    source = "root"
    if await kb_access.can_read(db, user, space):
        docs = list((await db.execute(
            select(KbDocument).where(KbDocument.space_id == space.id, KbDocument.pinned_at.is_not(None))
            .order_by(KbDocument.pinned_at).limit(KB_DOCS)
        )).scalars())
        if docs:
            source = "pinned"
        else:
            docs = list((await db.execute(
                select(KbDocument).where(KbDocument.space_id == space.id, KbDocument.folder_id.is_(None))
                .order_by(KbDocument.title).limit(KB_DOCS)
            )).scalars())
    return {
        "space": {"id": str(space.id), "name": await kb_service.space_name(db, space)},
        "source": source,
        "documents": [
            {"id": str(d.id), "title": d.title, "link": f"{public}/kb/doc/{d.id}",
             "excerpt": (d.body_md or "")[:EXCERPT_CHARS]}
            for d in docs
        ],
    }


async def _memory(db: AsyncSession, user: User, project: Project) -> dict[str, Any]:
    scopes = await readable_scopes(db, user)
    summary = await db.scalar(
        select(MemCard.summary_md).join(MemEntity, MemEntity.id == MemCard.entity_id)
        .where(MemEntity.project_id == project.id, MemCard.scope_kind == ScopeKind.project, scopes.clause(MemCard))
        .limit(1)
    )
    conclusions = (await db.execute(
        select(MemConclusion).join(MemEntity, MemEntity.id == MemConclusion.entity_id)
        .where(MemEntity.project_id == project.id, MemConclusion.status == ConclusionStatus.active,
               scopes.clause(MemConclusion))
        .order_by(MemConclusion.pinned.desc(), MemConclusion.created_at.desc()).limit(CONCLUSIONS)
    )).scalars()
    return {
        "summary": (summary or "")[:CARD_CHARS],
        "conclusions": [{"text": c.text, "kind": str(c.kind), "pinned": c.pinned} for c in conclusions],
    }


async def _designs_and_plans(db: AsyncSession, project: Project, public: str) -> list[dict[str, Any]]:
    rows = (await db.execute(
        select(WorkflowDocument, Task.number, Task.title).join(Task, Task.id == WorkflowDocument.task_id)
        .where(Task.project_id == project.id, WorkflowDocument.status == DocStatus.approved)
        .order_by(WorkflowDocument.decided_at.desc().nulls_last(), WorkflowDocument.created_at.desc())
    )).all()
    picked, seen = [], set()
    for doc, number, title in rows:
        if (doc.task_id, doc.kind) in seen:
            continue
        seen.add((doc.task_id, doc.kind))
        picked.append((doc, number, title))
        if len(picked) == DOCUMENTS:
            break
    filed = {
        (f.task_id, str(f.kind)): f.document_id
        for f in (await db.execute(
            select(KbFiling).where(KbFiling.task_id.in_({doc.task_id for doc, _, _ in picked}))
        )).scalars()
    } if picked else {}
    out = []
    for doc, number, title in picked:
        document_id = filed.get((doc.task_id, str(doc.kind)))
        out.append({
            "task_key": f"{project.key}-{number}",
            "title": title,
            "kind": str(doc.kind),
            "approved_at": doc.decided_at.isoformat() if doc.decided_at else None,
            "link": f"{public}/kb/doc/{document_id}" if document_id
            else f"{public}/projects/{project.key}/tasks/{number}",
        })
    return out


def _size(out: dict[str, Any]) -> int:
    return len(json.dumps(out, ensure_ascii=False))


def _at(out: dict[str, Any], path: str) -> tuple[dict[str, Any], str]:
    """The dict holding `path`'s last part, and that part ("memory.summary" -> (out["memory"], "summary"))."""
    *parents, last = path.split(".")
    holder = out
    for part in parents:
        holder = holder[part]
    return holder, last


def _cut(out: dict[str, Any], name: str) -> None:
    if name not in out["truncated"]:
        out["truncated"].append(name)


def _fit(out: dict[str, Any]) -> dict[str, Any]:
    """Shortens the later lists, then the summary and the description, until the JSON is within BRIEF_LIMIT."""
    for name in _LISTS:
        holder, key = _at(out, name)
        while _size(out) > BRIEF_LIMIT and holder[key]:
            holder[key].pop()
            _cut(out, name)
    for name in _TEXTS:
        holder, key = _at(out, name)
        while _size(out) > BRIEF_LIMIT and holder[key]:
            _cut(out, name)
            # each character takes at least one character of JSON, so cutting the excess may be enough at once
            holder[key] = holder[key][:max(0, len(holder[key]) - (_size(out) - BRIEF_LIMIT))]
    return out
