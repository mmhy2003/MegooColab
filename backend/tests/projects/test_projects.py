import pytest

from app.auth.models import Role
from tests.factories import login, make_team, make_user

DEFAULT_COLUMNS = [
    ("Backlog", "before"),
    ("To Do", "before"),
    ("In Progress", "working"),
    ("In Review", "review"),
    ("Done", "done"),
]


async def _manager_with_team(client, db):
    m = await make_user(db, role=Role.manager)
    team = await make_team(db, m)
    await login(client, m)
    return m, team


async def _create(client, team, key="PAY", **kw):
    return await client.post(
        "/api/projects",
        json={"key": key, "name": kw.get("name", "Payments"), "description": "", "team_ids": [str(team.id)]},
    )


async def test_create_project_creates_default_columns(client, db):
    _, team = await _manager_with_team(client, db)
    r = await _create(client, team)
    assert r.status_code == 201
    assert r.json()["key"] == "PAY" and r.json()["sprints_enabled"] is True
    cols = (await client.get("/api/projects/PAY/columns")).json()
    assert [(c["name"], c["category"]) for c in cols] == DEFAULT_COLUMNS


@pytest.mark.parametrize("key,code", [("P", 422), ("1AB", 422), ("pay", 422), ("TOOLONGKEY1", 422), ("PAY", 201)])
async def test_project_key_validation(client, db, key, code):
    _, team = await _manager_with_team(client, db)
    assert (await _create(client, team, key=key)).status_code == code


async def test_duplicate_key_409(client, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    assert (await _create(client, team)).status_code == 409


async def test_project_requires_a_team(client, db):
    await _manager_with_team(client, db)
    r = await client.post("/api/projects", json={"key": "PAY", "name": "P", "description": "", "team_ids": []})
    assert r.status_code == 422


async def test_manager_cannot_use_team_they_are_not_in(client, db):
    await _manager_with_team(client, db)
    other_team = await make_team(db)
    assert (await _create(client, other_team)).status_code == 403


async def test_member_cannot_create_project(client, db):
    u = await make_user(db, role=Role.member)
    team = await make_team(db, u)
    await login(client, u)
    assert (await _create(client, team)).status_code == 403


async def test_access_follows_team_membership(client, client_factory, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    outsider = await make_user(db)
    oc = client_factory()
    await login(oc, outsider)
    assert (await oc.get("/api/projects/PAY")).status_code == 404
    assert (await oc.get("/api/projects")).json() == []
    r = await client.put(f"/api/teams/{team.id}/members", json={"user_ids": [str(u) for u in await _member_ids(client, team)] + [str(outsider.id)]})
    assert r.status_code == 200
    assert (await oc.get("/api/projects/PAY")).status_code == 200
    assert [p["key"] for p in (await oc.get("/api/projects")).json()] == ["PAY"]


async def _member_ids(client, team):
    return [m["id"] for m in (await client.get(f"/api/teams/{team.id}")).json()["members"]]


async def test_project_ref_accepts_uuid(client, db):
    _, team = await _manager_with_team(client, db)
    pid = (await _create(client, team)).json()["id"]
    assert (await client.get(f"/api/projects/{pid}")).json()["key"] == "PAY"


async def test_viewer_cannot_write(client, client_factory, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.get("/api/projects/PAY")).status_code == 200
    assert (await vc.patch("/api/projects/PAY", json={"name": "X"})).status_code == 403
    assert (await vc.post("/api/projects/PAY/labels", json={"name": "bug", "color": "#ff0000"})).status_code == 403


async def test_manager_outside_teams_cannot_edit(client, client_factory, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    admin = await make_user(db, role=Role.admin)
    ac = client_factory()
    await login(ac, admin)
    other_manager = await make_user(db, role=Role.manager)
    await ac.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team)})
    mc = client_factory()
    await login(mc, other_manager)
    assert (await mc.patch("/api/projects/PAY", json={"name": "X"})).status_code == 404
    assert (await ac.patch("/api/projects/PAY", json={"name": "Payments 2", "sprints_enabled": False})).json()["sprints_enabled"] is False


async def test_only_admin_deletes_project(client, client_factory, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    assert (await client.delete("/api/projects/PAY")).status_code == 403
    admin = await make_user(db, role=Role.admin)
    ac = client_factory()
    await login(ac, admin)
    assert (await ac.delete("/api/projects/PAY")).status_code == 204
    assert (await ac.get("/api/projects/PAY")).status_code == 404


async def test_delete_team_with_projects_409(client, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    assert (await client.delete(f"/api/teams/{team.id}")).status_code == 409
    detail = (await client.get(f"/api/teams/{team.id}")).json()
    assert [p["key"] for p in detail["projects"]] == ["PAY"]
    assert (await client.get("/api/teams")).json()[0]["project_count"] == 1


async def test_repositories_and_labels_crud(client, db):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    r = await client.post("/api/projects/PAY/repositories", json={"name": "api", "url": "https://github.com/acme/api", "provider": "github"})
    assert r.status_code == 201 and r.json()["default_branch"] == "main"
    repo_id = r.json()["id"]
    assert (await client.patch(f"/api/projects/PAY/repositories/{repo_id}", json={"default_branch": "develop"})).json()["default_branch"] == "develop"
    assert len((await client.get("/api/projects/PAY/repositories")).json()) == 1
    assert (await client.delete(f"/api/projects/PAY/repositories/{repo_id}")).status_code == 204

    r = await client.post("/api/projects/PAY/labels", json={"name": "bug", "color": "#FF2A6D"})
    assert r.status_code == 201
    assert (await client.post("/api/projects/PAY/labels", json={"name": "bug", "color": "#000000"})).status_code == 409
    assert (await client.post("/api/projects/PAY/labels", json={"name": "x", "color": "red"})).status_code == 422
    assert [l["name"] for l in (await client.get("/api/projects/PAY/labels")).json()] == ["bug"]


async def test_send_back_setting_defaults_off_and_patches(client, client_factory, db):
    """Piece 3: a project chooses whether changes requested on its pull requests send the task back to its agent."""
    _, team = await _manager_with_team(client, db)
    created = (await _create(client, team)).json()
    assert created["send_back_on_changes_requested"] is False
    r = await client.patch("/api/projects/PAY", json={"send_back_on_changes_requested": True})
    assert r.status_code == 200 and r.json()["send_back_on_changes_requested"] is True
    assert (await client.get("/api/projects/PAY")).json()["send_back_on_changes_requested"] is True
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.patch("/api/projects/PAY", json={"send_back_on_changes_requested": False})).status_code == 403


async def test_tolerate_known_test_failures_setting(client, client_factory, db):
    """MC-97: a project chooses whether flaky tests and tests that also fail on the start commit block the finish."""
    _, team = await _manager_with_team(client, db)
    created = (await _create(client, team)).json()
    assert created["tolerate_known_test_failures"] is True
    r = await client.patch("/api/projects/PAY", json={"tolerate_known_test_failures": False})
    assert r.status_code == 200 and r.json()["tolerate_known_test_failures"] is False
    assert (await client.get("/api/projects/PAY")).json()["tolerate_known_test_failures"] is False
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.patch("/api/projects/PAY", json={"tolerate_known_test_failures": True})).status_code == 403


async def test_record_test_baseline_setting(client, client_factory, db):
    """MC-99: a project chooses whether step 1 records a test baseline, so new failures are marked during Build."""
    _, team = await _manager_with_team(client, db)
    created = (await _create(client, team)).json()
    assert created["record_test_baseline"] is True
    r = await client.patch("/api/projects/PAY", json={"record_test_baseline": False})
    assert r.status_code == 200 and r.json()["record_test_baseline"] is False
    assert (await client.get("/api/projects/PAY")).json()["record_test_baseline"] is False
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.patch("/api/projects/PAY", json={"record_test_baseline": True})).status_code == 403


async def _auto_start_audits(db):
    from sqlalchemy import select

    from app.audit.models import AuditLog

    rows = (await db.execute(
        select(AuditLog).where(AuditLog.action == "project.auto_start_changed").order_by(AuditLog.created_at)
    )).scalars().all()
    return [r.data for r in rows]


async def test_auto_start_setting(client, client_factory, db):
    """MC-307: managers turn on starting the next sprint task when one finishes; who turned it on is the starter."""
    m, team = await _manager_with_team(client, db)
    created = (await _create(client, team)).json()
    assert (created["auto_start_next"], created["auto_start_limit"]) == (False, 1)
    assert (created["auto_start_by"], created["auto_start_by_name"]) == (None, None)
    r = await client.patch("/api/projects/PAY", json={"auto_start_next": True, "auto_start_limit": 3})
    assert r.status_code == 200, r.text
    got = r.json()
    assert (got["auto_start_next"], got["auto_start_limit"]) == (True, 3)
    assert (got["auto_start_by"], got["auto_start_by_name"]) == (str(m.id), m.name)
    again = (await client.get("/api/projects/PAY")).json()
    assert {k: again[k] for k in got if k.startswith("auto_start")} == {k: got[k] for k in got if k.startswith("auto_start")}
    assert await _auto_start_audits(db) == [{"on": True}]
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.patch("/api/projects/PAY", json={"auto_start_next": False})).status_code == 403


@pytest.mark.parametrize("limit,code", [(0, 422), (11, 422), (10, 200)])
async def test_auto_start_limit_bounds(client, db, limit, code):
    _, team = await _manager_with_team(client, db)
    await _create(client, team)
    assert (await client.patch("/api/projects/PAY", json={"auto_start_limit": limit})).status_code == code


async def test_auto_start_starter_changes_only_on_off_to_on(client, client_factory, db):
    """Another manager saving other options while it is on does not become the starter."""
    m, team = await _manager_with_team(client, db)
    await _create(client, team)
    await client.patch("/api/projects/PAY", json={"auto_start_next": True})
    m2 = await make_user(db, role=Role.manager)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(m2.id)]})
    mc = client_factory()
    await login(mc, m2)
    r = await mc.patch("/api/projects/PAY", json={"auto_start_next": True, "record_test_baseline": False})
    assert r.status_code == 200, r.text
    assert r.json()["auto_start_by"] == str(m.id)
    assert await _auto_start_audits(db) == [{"on": True}]
    r = await mc.patch("/api/projects/PAY", json={"auto_start_next": False})
    assert (r.json()["auto_start_next"], r.json()["auto_start_by"]) == (False, None)
    assert await _auto_start_audits(db) == [{"on": True}, {"on": False}]
    r = await mc.patch("/api/projects/PAY", json={"auto_start_next": True})
    assert (r.json()["auto_start_by"], r.json()["auto_start_by_name"]) == (str(m2.id), m2.name)


async def test_pr_review_defaults_none_and_patches(client, client_factory, db):
    """Piece 4: who reviews a task's pull request (none, a human, or an agent), replacing the human review checkbox."""
    from app.agents.models import Agent

    m, team = await _manager_with_team(client, db)
    created = (await _create(client, team)).json()
    assert (created["pr_review"], created["pr_reviewer_agent_id"]) == ("none", None)
    assert "require_human_code_review" not in created
    agent = Agent(owner_id=m.id, name="review-bot", program="claude_code")
    db.add(agent)
    await db.commit()
    r = await client.patch("/api/projects/PAY", json={"pr_review": "agent", "pr_reviewer_agent_id": str(agent.id)})
    assert r.status_code == 200, r.text
    assert (r.json()["pr_review"], r.json()["pr_reviewer_agent_id"]) == ("agent", str(agent.id))
    assert (await client.patch("/api/projects/PAY", json={"pr_review": "robots"})).status_code == 422
    r = await client.patch("/api/projects/PAY", json={"pr_reviewer_agent_id": None})
    assert r.json()["pr_reviewer_agent_id"] is None and r.json()["pr_review"] == "agent"
    v = await make_user(db, role=Role.viewer)
    await client.put(f"/api/teams/{team.id}/members", json={"user_ids": await _member_ids(client, team) + [str(v.id)]})
    vc = client_factory()
    await login(vc, v)
    assert (await vc.patch("/api/projects/PAY", json={"pr_review": "none"})).status_code == 403


def test_migration_maps_the_old_checkbox():
    from pathlib import Path

    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_pr_review.py")
    source = path.read_text()
    assert "pr_review = 'human'" in source and "require_human_code_review" in source
    assert "default_pr_review = 'human'" in source and "default_require_human_code_review" in source
