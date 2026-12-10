"""my_projects and project_for_repo: an IDE agent learns which MegooColab project its repository is (MC-344)."""

import uuid

from sqlalchemy import update

from app.projects.models import Project, ProjectRepository
from tests.factories import login, make_project, make_user
from tests.mcp.test_mcp import _mint, call, mcp_session
from tests.mcp.test_workflow_tools import _run_token, _tool
from tests.workflow.test_engine import _started


async def _repo(db, project: dict, url: str, name: str = "pay") -> None:
    db.add(ProjectRepository(project_id=uuid.UUID(project["id"]), name=name, url=url, provider="github"))
    await db.commit()


async def _archive(db, project: dict) -> None:
    await db.execute(update(Project).where(Project.id == uuid.UUID(project["id"])).values(status="archived"))
    await db.commit()


async def _mine(client_factory, db, *keys: str):
    """A member of every project in `keys` (each made by its own manager): (member, the member's token, projects)."""
    member = await make_user(db)
    projects = {}
    for key in keys:
        projects[key], _, _ = await make_project(client_factory(), db, key, member)
    mc = client_factory()
    await login(mc, member)
    return member, await _mint(mc), projects


async def test_my_projects_lists_only_mine_and_not_archived(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "PAY", "OLD", "AAA")
    await make_project(client_factory(), db, "ZZZ")  # not mine
    await _archive(db, projects["OLD"])
    await _repo(db, projects["PAY"], "https://github.com/acme/pay")

    async with mcp_session(app, token) as s:
        err, out = await call(s, "my_projects")
    assert not err, out
    assert [p["key"] for p in out] == ["AAA", "PAY"]
    pay = out[1]
    assert pay["name"] == "Project PAY" and pay["description"] == ""
    assert pay["repositories"] == [{"name": "pay", "url": "https://github.com/acme/pay"}]
    assert pay["kb_space"]["name"] == "PAY — Project PAY" and uuid.UUID(pay["kb_space"]["id"])
    assert out[0]["repositories"] == []


async def test_my_projects_cuts_the_description(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "PAY")
    await db.execute(update(Project).where(Project.key == "PAY").values(description="x" * 500))
    await db.commit()
    async with mcp_session(app, token) as s:
        _, out = await call(s, "my_projects")
    assert out[0]["description"] == "x" * 200


async def test_my_projects_strips_credentials(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "PAY")
    await _repo(db, projects["PAY"], "https://bot:s3cret@github.com/acme/pay.git")
    await _repo(db, projects["PAY"], "git@github.com:acme/pay-ops.git", name="ops")

    async with mcp_session(app, token) as s:
        _, out = await call(s, "my_projects")
    urls = sorted(r["url"] for r in out[0]["repositories"])
    assert urls == ["github.com:acme/pay-ops.git", "https://github.com/acme/pay.git"]
    assert "s3cret" not in str(out) and "bot" not in str(out)


async def test_project_for_repo_matches_https_ssh_scp(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "PAY")
    await _repo(db, projects["PAY"], "https://GitHub.com/Acme/Pay.git")

    async with mcp_session(app, token) as s:
        for remote in ("https://github.com/acme/pay", "git@github.com:acme/pay.git", "ssh://git@github.com:22/acme/pay"):
            err, out = await call(s, "project_for_repo", remote_url=remote)
            assert not err, out
            assert out == [{"key": "PAY", "name": "Project PAY",
                            "repository": {"name": "pay", "url": "https://GitHub.com/Acme/Pay.git"}}], remote


async def test_project_for_repo_hides_unreadable_projects(app, client_factory, db, mcp_running):
    _, token, _ = await _mine(client_factory, db, "PAY")
    other, _, _ = await make_project(client_factory(), db, "SEC")
    await _repo(db, other, "https://github.com/acme/secret")

    async with mcp_session(app, token) as s:
        err, out = await call(s, "project_for_repo", remote_url="git@github.com:acme/secret.git")
    assert not err and out == []


async def test_project_for_repo_returns_both_sharing_projects(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "WEB", "API")
    await _repo(db, projects["WEB"], "https://bot:tok@github.com/acme/mono.git", name="mono")
    await _repo(db, projects["API"], "git@github.com:acme/mono.git", name="mono")
    await _archive(db, projects["WEB"])  # archived projects still say which project a repository is

    async with mcp_session(app, token) as s:
        err, out = await call(s, "project_for_repo", remote_url="https://github.com/acme/mono")
    assert not err, out
    assert out == [
        {"key": "API", "name": "Project API", "repository": {"name": "mono", "url": "github.com:acme/mono.git"}},
        {"key": "WEB", "name": "Project WEB", "repository": {"name": "mono", "url": "https://github.com/acme/mono.git"}},
    ]


async def test_project_for_repo_no_match_is_empty(app, client_factory, db, mcp_running):
    _, token, projects = await _mine(client_factory, db, "PAY")
    await _repo(db, projects["PAY"], "https://github.com/acme/pay")
    async with mcp_session(app, token) as s:
        err, out = await call(s, "project_for_repo", remote_url="https://github.com/acme/other")
    assert not err and out == []


async def test_invalid_remote_url(app, client_factory, db, mcp_running):
    _, token, _ = await _mine(client_factory, db, "PAY")
    async with mcp_session(app, token) as s:
        for bad in ("not a url", "/local/path", "ftp://h.io/o/r"):
            err, text = await call(s, "project_for_repo", remote_url=bad)
            assert err and "invalid_remote_url" in text, bad


async def test_project_tools_refused_in_runs(db, tc_factory):
    tc = tc_factory(lifespan=True)
    _, run = await _started(db, tc)
    token = await _run_token(run)
    for name, args in (("my_projects", {}), ("project_for_repo", {"remote_url": "https://github.com/acme/pay"})):
        err, text = _tool(tc, token, name, **args)
        assert err and "not_allowed_in_role" in text, name
