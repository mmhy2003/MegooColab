"""A project keeps the list of projects it depends on (MC-344): who sets it, what is valid, what stays listed."""

import uuid

from sqlalchemy import select

from app.audit.models import AuditLog
from app.auth.models import Role
from app.projects.models import Project, ProjectStatus
from tests.factories import login, make_project, make_user


async def _three(client, db):
    """HLW and PAY, then SVIP (signed in as SVIP's manager). Returns (hlw, pay, svip_manager)."""
    hlw, _, _ = await make_project(client, db, "HLW")
    pay, _, _ = await make_project(client, db, "PAY")
    _, manager, _ = await make_project(client, db, "SVIP")
    return hlw, pay, manager


def _keys(body):
    return [p["key"] for p in body["depends_on"]]


async def test_set_and_read_depends_on(client, db):
    hlw, pay, manager = await _three(client, db)
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": [pay["id"], hlw["id"], pay["id"]]})
    assert r.status_code == 200, r.text
    assert _keys(r.json()) == ["HLW", "PAY"]
    assert r.json()["depends_on"][0] == {"id": hlw["id"], "key": "HLW", "name": "Project HLW"}
    assert _keys((await client.get("/api/projects/SVIP")).json()) == ["HLW", "PAY"]
    row = await db.scalar(select(AuditLog).where(AuditLog.action == "project.depends_on_changed"))
    assert row.actor_user_id == manager.id and row.data == {"depends_on": ["HLW", "PAY"]}


async def test_other_changes_leave_the_list(client, db):
    hlw, _, _ = await _three(client, db)
    await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"]]})
    r = await client.patch("/api/projects/SVIP", json={"name": "Salsa"})
    assert _keys(r.json()) == ["HLW"]
    assert (await db.scalar(
        select(AuditLog.id).where(AuditLog.action == "project.depends_on_changed").offset(1)
    )) is None


async def test_clear_depends_on(client, db):
    hlw, pay, _ = await _three(client, db)
    await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"], pay["id"]]})
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": []})
    assert r.status_code == 200 and r.json()["depends_on"] == []


async def test_itself_is_invalid(client, db):
    hlw, _, _ = await _three(client, db)
    svip = (await client.get("/api/projects/SVIP")).json()
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"], svip["id"]]})
    assert r.status_code == 422 and r.json()["detail"] == "invalid_dependency"
    assert (await client.get("/api/projects/SVIP")).json()["depends_on"] == []


async def test_unknown_is_invalid(client, db):
    await _three(client, db)
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": [str(uuid.uuid4())]})
    assert r.status_code == 422 and r.json()["detail"] == "invalid_dependency"


async def test_more_than_20_is_422(client, db):
    await _three(client, db)
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": [str(uuid.uuid4()) for _ in range(21)]})
    assert r.status_code == 422


async def test_member_cannot_set(client, db):
    hlw, _, _ = await make_project(client, db, "HLW")
    member = await make_user(db)
    await make_project(client, db, "SVIP", member)
    await login(client, member)
    r = await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"]]})
    assert r.status_code == 403


async def test_archived_dependency_stays_listed(client, db):
    hlw, _, _ = await _three(client, db)
    await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"]]})
    project = await db.get(Project, uuid.UUID(hlw["id"]))
    project.status = ProjectStatus.archived
    await db.commit()
    assert _keys((await client.get("/api/projects/SVIP")).json()) == ["HLW"]


async def test_deleted_project_leaves_the_list(client, db):
    hlw, pay, _ = await _three(client, db)
    await client.patch("/api/projects/SVIP", json={"depends_on_ids": [hlw["id"], pay["id"]]})
    await login(client, await make_user(db, role=Role.admin))
    assert (await client.delete("/api/projects/HLW")).status_code == 204
    assert _keys((await client.get("/api/projects/SVIP")).json()) == ["PAY"]
