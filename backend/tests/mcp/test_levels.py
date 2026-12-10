"""The MCP endpoint takes a token of every level and stamps its last use on every call, and each level may call
and list only its own tools (MC-344)."""

import uuid
from datetime import timedelta

from sqlalchemy import update

from app.auth.models import PersonalAccessToken
from app.core.db import SessionLocal
from app.mcp_server.levels import READ_AND_ASK
from app.mcp_server.server import INSTRUCTIONS
from tests.factories import login, make_user
from tests.mcp.test_kb_tools import _spaces
from tests.mcp.test_mcp import _mint, initialized_session, mcp_session
from tests.mcp.test_workflow_tools import _run_token, _tool
from tests.runner.test_protocol_v2 import MCP_HEADERS
from tests.runner.test_runner_ws import _login
from tests.workflow.test_engine import _started


def _token(tc, *scopes: str) -> dict:
    r = tc.post("/api/tokens", json={"name": "t", "scopes": list(scopes)})
    assert r.status_code == 201, r.text
    return r.json()


def _last_used(tc, token_id: str) -> str | None:
    r = tc.get("/api/tokens")
    assert r.status_code == 200, r.text
    return next(t["last_used_at"] for t in r.json() if t["id"] == token_id)


async def _signed_in(db, tc_factory):
    user = await make_user(db)
    tc = tc_factory(lifespan=True)
    _login(tc, user)
    return user, tc


async def test_each_level_authenticates(db, tc_factory):
    user, tc = await _signed_in(db, tc_factory)
    for scopes in (["mcp_read"], ["mcp_knowledge"], ["mcp"], ["mcp_read", "runner"]):
        err, me = _tool(tc, _token(tc, *scopes)["secret"], "whoami")
        assert not err and me["id"] == str(user.id), (scopes, me)


async def test_runner_only_token_still_401(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    err, detail = _tool(tc, _token(tc, "runner")["secret"], "whoami")
    assert err and detail == "invalid_token"


async def test_last_used_is_stamped_on_every_call(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    minted = _token(tc, "mcp_read")
    assert not _tool(tc, minted["secret"], "whoami")[0]
    first = _last_used(tc, minted["token"]["id"])
    assert first is not None
    async with SessionLocal() as s:  # 30 s ago: the one-minute throttle would leave it there
        await s.execute(
            update(PersonalAccessToken)
            .where(PersonalAccessToken.id == uuid.UUID(minted["token"]["id"]))
            .values(last_used_at=PersonalAccessToken.last_used_at - timedelta(seconds=30))
        )
        await s.commit()
    earlier = _last_used(tc, minted["token"]["id"])
    assert not _tool(tc, minted["secret"], "whoami")[0]
    assert _last_used(tc, minted["token"]["id"]) > earlier


# --- the gate: one allow-list per level, every tool classified ---

FULL_ONLY = frozenset({
    "create_task", "update_task", "move_task", "comment_on_task", "delete_task", "create_sprint", "update_sprint",
    "start_sprint", "complete_sprint", "delete_sprint", "set_task_sprint", "ask_human", "get_form_guide", "show_card",
    "get_card_guide", "get_panel_guide", "submit_design", "submit_plan", "complete_step", "submit_review",
    "report_finish", "report_test_failures", "report_pr_fix", "submit_pr_review", "show_mockup", "record_decision",
    "record_tests", "kb_draft_read", "kb_draft_submit", "submit_cron_report", "submit_answer",
})
_DUMMY = {"string": "x", "integer": 1, "number": 1, "boolean": False, "array": [], "object": {}}


def _tools(tc, token: str) -> dict[str, dict]:
    r = tc.post(
        "/api/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    return {t["name"]: t for t in r.json()["result"]["tools"]}


def _type(prop: dict) -> str:
    if "anyOf" in prop:
        return next(_type(p) for p in prop["anyOf"] if p.get("type") != "null")
    return prop.get("type", "string")  # untyped (`Any`, e.g. record_tests' passed): any value validates


def _dummy_args(schema: dict) -> dict:
    """Arguments that pass the input schema, so a refusal comes from the gate and not from validation."""
    props = schema.get("properties", {})
    return {name: _DUMMY[_type(props[name])] for name in schema.get("required", [])}


async def test_every_tool_is_classified(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    names = set(_tools(tc, _token(tc, "mcp")["secret"]))
    assert len(READ_AND_ASK) == 22
    assert not READ_AND_ASK & FULL_ONLY and "kb_write" not in READ_AND_ASK | FULL_ONLY
    assert names == READ_AND_ASK | {"kb_write"} | FULL_ONLY


async def test_read_token_refused_outside_allow_list(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    tools = _tools(tc, _token(tc, "mcp")["secret"])
    read = _token(tc, "mcp_read")["secret"]
    for name in sorted(FULL_ONLY | {"kb_write"}):
        err, text = _tool(tc, read, name, **_dummy_args(tools[name]["inputSchema"]))
        assert err and "scope_read_only" in text, (name, text)


async def test_read_token_allowed_inside_allow_list(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    tools = _tools(tc, _token(tc, "mcp")["secret"])
    read = _token(tc, "mcp_read")["secret"]
    for name in sorted(READ_AND_ASK):
        args = _dummy_args(tools[name]["inputSchema"])
        if name == "wait_for_answer":
            args["timeout_seconds"] = 1
        err, text = _tool(tc, read, name, **args)
        assert not (err and "scope_" in str(text)), (name, text)


async def test_knowledge_token(db, tc_factory):
    tc = tc_factory(lifespan=True)
    b, _ = await _started(db, tc)
    _, pspace, _ = await _spaces(db, b)
    tools = _tools(tc, _token(tc, "mcp")["secret"])
    knowledge = _token(tc, "mcp_knowledge")["secret"]
    err, out = _tool(tc, knowledge, "kb_write", space_id=str(pspace.id), title="Webhooks", body_md="How.")
    assert not err and out["title"] == "Webhooks", out
    for name in sorted(FULL_ONLY):
        err, text = _tool(tc, knowledge, name, **_dummy_args(tools[name]["inputSchema"]))
        assert err and "scope_knowledge_only" in text, (name, text)


async def test_full_and_run_tokens_unchanged(db, tc_factory):
    tc = tc_factory(lifespan=True)
    _, run = await _started(db, tc)
    err, out = _tool(tc, _token(tc, "mcp")["secret"], "create_task", project_key="PAY", title="Gate")
    assert not err and out["title"] == "Gate", out
    token = await _run_token(run, workflow_role="brainstorm")
    for name, args in (("list_projects", {}), ("create_task", {"project_key": "PAY", "title": "No"})):
        err, text = _tool(tc, token, name, **args)
        assert err and "not_allowed_in_role" in text and "scope_" not in text, (name, text)


async def test_gate_keeps_input_schemas(db, tc_factory):
    _, tc = await _signed_in(db, tc_factory)
    tools = _tools(tc, _token(tc, "mcp")["secret"])
    kb = tools["kb_search"]["inputSchema"]
    assert kb["required"] == ["query"] and "space_id" in kb["properties"]
    ask = tools["ask_project"]["inputSchema"]["properties"]
    assert {"project_key", "question", "wait", "follow_up_to"} <= set(ask)


# --- hiding: tools/list shows only what the level may call ---


async def test_tools_list_by_level(app, client, db, mcp_running):
    await login(client, await make_user(db))
    for scopes, expected in (
        (["mcp_read"], READ_AND_ASK),
        (["mcp_knowledge"], READ_AND_ASK | {"kb_write"}),
        (["mcp"], READ_AND_ASK | {"kb_write"} | FULL_ONLY),
    ):
        async with mcp_session(app, await _mint(client, scopes)) as s:
            names = {t.name for t in (await s.list_tools()).tools}
        assert names == expected, scopes
    assert len(READ_AND_ASK | {"kb_write"} | FULL_ONLY) == 54


async def test_run_token_sees_every_tool(db, tc_factory):
    tc = tc_factory(lifespan=True)
    _, run = await _started(db, tc)
    assert set(_tools(tc, await _run_token(run))) == READ_AND_ASK | {"kb_write"} | FULL_ONLY


async def test_other_methods_untouched(app, client, db, mcp_running):
    await login(client, await make_user(db))
    async with initialized_session(app, await _mint(client, ("mcp_read",))) as (_, result):
        assert result.instructions == INSTRUCTIONS
