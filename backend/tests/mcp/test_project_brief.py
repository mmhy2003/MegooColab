"""project_brief: one call brings an IDE agent up to date on a project (MC-344)."""

import json
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import update

from app.core.config import get_settings
from app.kb import access as kb_access
from app.kb.models import KbDocument, KbFiling, KbFolder
from app.memory import entities
from app.memory.models import EntityKind, MemCard, MemConclusion, ScopeKind
from app.projects.models import Project, ProjectDependency
from app.workflow.models import DocKind, DocStatus, WorkflowDocument
from tests.factories import login, make_project, make_team, make_user
from tests.mcp.test_mcp import _mint, call, mcp_session
from tests.mcp.test_project_tools import _archive, _repo
from tests.mcp.test_workflow_tools import _run_token, _tool
from tests.workflow.test_engine import _started

T0 = datetime(2026, 1, 1, tzinfo=UTC)


async def _world(client_factory, db, key: str = "PAY"):
    """A member of `key`: (member's token, project, a client logged in as its manager)."""
    member = await make_user(db)
    mgr_client = client_factory()
    project, _, _ = await make_project(mgr_client, db, key, member)
    mc = client_factory()
    await login(mc, member)
    return await _mint(mc), project, mgr_client


async def _brief(app, token: str, key: str = "PAY"):
    async with mcp_session(app, token) as s:
        return await call(s, "project_brief", project_key=key)


async def _doc(db, project: dict, title: str, body: str = "", pinned_at=None, folder_id=None) -> KbDocument:
    space = await kb_access.space_for_project(db, project["id"])
    doc = KbDocument(space_id=space.id, title=title, body_md=body, pinned_at=pinned_at, folder_id=folder_id)
    db.add(doc)
    await db.commit()
    return doc


async def _task(client, title: str) -> dict:
    r = await client.post("/api/projects/PAY/tasks", json={"title": title})
    assert r.status_code == 201, r.text
    return r.json()


async def _approved(db, task: dict, kind: DocKind, decided_at, status=DocStatus.approved, version=1):
    db.add(WorkflowDocument(task_id=uuid.UUID(task["id"]), kind=kind, version=version, body_md="# Doc",
                            status=status, decided_at=decided_at))
    await db.commit()


async def _fact(db, pid, text: str, *, pinned=False, created_at=None, scope=None):
    entity = await entities.ensure_entity(db, EntityKind.project, pid)
    kind, ref = scope or (ScopeKind.project, pid)
    db.add(MemConclusion(entity_id=entity.id, text=text, kind="observed", pinned=pinned, scope_kind=kind,
                         scope_team_id=ref if kind == ScopeKind.team else None,
                         scope_project_id=ref if kind == ScopeKind.project else None,
                         **({"created_at": created_at} if created_at else {})))
    await db.commit()


async def _card(db, pid, summary: str):
    entity = await entities.ensure_entity(db, EntityKind.project, pid)
    db.add(MemCard(entity_id=entity.id, summary_md=summary, scope_kind=ScopeKind.project, scope_project_id=pid))
    await db.commit()


async def test_brief_contents(app, client_factory, db, mcp_running):
    token, project, mgr = await _world(client_factory, db)
    pid = uuid.UUID(project["id"])
    public = get_settings().public_url.rstrip("/")
    await db.execute(update(Project).where(Project.id == pid).values(description="Payments service."))
    hlw, _, _ = await make_project(client_factory(), db, "HLW")
    old, _, _ = await make_project(client_factory(), db, "OLD")
    await db.execute(update(Project).where(Project.key == "HLW").values(description="h" * 400))
    for dep in (hlw, old):
        db.add(ProjectDependency(project_id=pid, depends_on_project_id=uuid.UUID(dep["id"])))
    await db.commit()
    await _archive(db, old)
    await _repo(db, project, "https://bot:s3cret@github.com/acme/pay.git")

    second = await _doc(db, project, "Runbook", "r" * 1000, pinned_at=T0 + timedelta(hours=1))
    first = await _doc(db, project, "Architecture", "Read me first.", pinned_at=T0)
    await _doc(db, project, "Not pinned", "x")

    await _card(db, pid, "PAY takes payments.")
    await _fact(db, pid, "Old fact", created_at=T0)
    await _fact(db, pid, "New fact", created_at=T0 + timedelta(days=1))
    await _fact(db, pid, "Pinned fact", pinned=True, created_at=T0 - timedelta(days=1))

    t1, t2, t3 = await _task(mgr, "Checkout"), await _task(mgr, "Refunds"), await _task(mgr, "Draft")
    await _approved(db, t1, DocKind.design, T0)
    await _approved(db, t2, DocKind.plan, T0 + timedelta(days=1))
    await _approved(db, t3, DocKind.design, None, status=DocStatus.submitted)
    filed = await _doc(db, project, "MC design copy")
    db.add(KbFiling(task_id=uuid.UUID(t1["id"]), kind="design", document_id=filed.id))
    await db.commit()

    err, out = await _brief(app, token, "pay")
    assert not err, out
    assert list(out) == ["project", "depends_on", "kb", "memory", "designs_and_plans", "repositories", "truncated"]
    assert out["project"] == {"key": "PAY", "name": "Project PAY", "description": "Payments service."}
    assert out["depends_on"] == [{"key": "HLW", "name": "Project HLW", "description": "h" * 200}]

    kb = out["kb"]
    assert kb["source"] == "pinned" and kb["space"]["name"] == "PAY — Project PAY"
    assert [d["title"] for d in kb["documents"]] == ["Architecture", "Runbook"]
    assert kb["documents"][0] == {"id": str(first.id), "title": "Architecture",
                                  "link": f"{public}/kb/doc/{first.id}", "excerpt": "Read me first."}
    assert kb["documents"][1]["excerpt"] == "r" * 300 and kb["documents"][1]["id"] == str(second.id)

    assert out["memory"]["summary"] == "PAY takes payments."
    assert [c["text"] for c in out["memory"]["conclusions"]] == ["Pinned fact", "New fact", "Old fact"]
    assert out["memory"]["conclusions"][0] == {"text": "Pinned fact", "kind": "observed", "pinned": True}

    dp = out["designs_and_plans"]
    assert [(d["task_key"], d["kind"]) for d in dp] == [(t2["key"], "plan"), (t1["key"], "design")]
    assert dp[0]["title"] == "Refunds" and dp[0]["approved_at"]
    assert dp[0]["link"] == f"{public}/projects/PAY/tasks/{t2['number']}"
    assert dp[1]["link"] == f"{public}/kb/doc/{filed.id}"

    assert out["repositories"] == [{"name": "pay", "url": "https://github.com/acme/pay.git"}]
    assert "s3cret" not in json.dumps(out)
    assert out["truncated"] == []


async def test_root_documents_when_nothing_is_pinned(app, client_factory, db, mcp_running):
    token, project, _ = await _world(client_factory, db)
    space = await kb_access.space_for_project(db, project["id"])
    folder = KbFolder(space_id=space.id, name="Deep")
    db.add(folder)
    await db.commit()
    await _doc(db, project, "Zeta")
    await _doc(db, project, "Alpha")
    await _doc(db, project, "In a folder", folder_id=folder.id)

    err, out = await _brief(app, token)
    assert not err, out
    assert out["kb"]["source"] == "root"
    assert [d["title"] for d in out["kb"]["documents"]] == ["Alpha", "Zeta"]


async def test_empty_project_returns_empty_sections(app, client_factory, db, mcp_running):
    token, _, _ = await _world(client_factory, db)
    err, out = await _brief(app, token)
    assert not err, out
    assert out["depends_on"] == [] and out["kb"]["documents"] == [] and out["kb"]["source"] == "root"
    assert out["memory"] == {"summary": "", "conclusions": []}
    assert out["designs_and_plans"] == [] and out["repositories"] == [] and out["truncated"] == []


async def test_memory_within_readable_scopes(app, client_factory, db, mcp_running):
    token, project, _ = await _world(client_factory, db)
    pid = uuid.UUID(project["id"])
    hidden = await make_team(db, await make_user(db))
    await _fact(db, pid, "Visible")
    await _fact(db, pid, "Team secret", scope=(ScopeKind.team, hidden.id))

    err, out = await _brief(app, token)
    assert not err, out
    assert [c["text"] for c in out["memory"]["conclusions"]] == ["Visible"]


async def test_unreadable_project_is_not_found(app, client_factory, db, mcp_running):
    token, _, _ = await _world(client_factory, db)
    await make_project(client_factory(), db, "SEC")
    for key in ("SEC", "NOPE"):
        err, text = await _brief(app, token, key)
        assert err and "project_not_found" in text, key


async def test_size_limit_with_oversized_data(app, client_factory, db, mcp_running):
    token, project, mgr = await _world(client_factory, db)
    pid = uuid.UUID(project["id"])
    await db.execute(update(Project).where(Project.id == pid).values(description="d" * 5000))
    await db.commit()
    for i in range(10):
        await _doc(db, project, f"Pinned {i} " + "t" * 150, "b" * 2000, pinned_at=T0 + timedelta(minutes=i))
        await _fact(db, pid, f"{i}" + "c" * 499)
    await _card(db, pid, "s" * 5000)
    for i in range(8):
        task = await _task(mgr, f"Task {i} " + "T" * 400)
        await _approved(db, task, DocKind.design, T0 + timedelta(hours=i))
    for i in range(30):
        await _repo(db, project, f"https://github.com/acme/{'r' * 60}{i}", name=f"repo-{i:02d}-" + "n" * 40)

    err, out = await _brief(app, token)
    assert not err, out
    assert len(json.dumps(out, ensure_ascii=False)) <= 12_000
    assert out["truncated"] and "repositories" in out["truncated"]
    assert out["project"]["key"] == "PAY" and out["project"]["name"] == "Project PAY"


async def test_refused_in_runs(db, tc_factory):
    tc = tc_factory(lifespan=True)
    _, run = await _started(db, tc)
    token = await _run_token(run)
    err, text = _tool(tc, token, "project_brief", project_key="PAY")
    assert err and "not_allowed_in_role" in text
