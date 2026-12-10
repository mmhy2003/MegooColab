"""Token levels (MC-344): what a personal MCP token may call. Full (`mcp`) and run tokens call everything; a
Read and ask or a Knowledge token only its allow-list. Checked in every tool before its body runs (the gate),
and tools outside the level are hidden from tools/list (a provisional SDK middleware: if it stops working the
tools show again but stay refused)."""

import functools
from typing import Any

from mcp.server.mcpserver.exceptions import ToolError

from app.mcp_server.auth import current_level

READ_AND_ASK = frozenset({
    "whoami", "list_projects", "my_projects", "project_for_repo", "project_brief", "list_tasks", "get_task",
    "list_sprints", "get_workflow", "get_document", "list_attachments", "get_attachment", "kb_search", "kb_list",
    "kb_read", "search_memory", "ask_memory", "find_answer", "ask_project", "get_question", "wait_for_answer",
    "withdraw_question",
})
KNOWLEDGE = READ_AND_ASK | {"kb_write"}
_ALLOWED = {"mcp_read": READ_AND_ASK, "mcp_knowledge": KNOWLEDGE}
_REFUSAL = {"mcp_read": "scope_read_only", "mcp_knowledge": "scope_knowledge_only"}


def allowed(level: str | None, name: str) -> bool:
    """None (a run token) and `mcp` (Full) may call every tool."""
    return level not in _ALLOWED or name in _ALLOWED[level]


def check(name: str) -> None:
    level = current_level.get()
    if not allowed(level, name):
        raise ToolError(_REFUSAL[level])


def install_gate(mcp) -> None:
    """Every tool registered after this call checks the caller's level first."""
    register = mcp.tool

    def tool(*args: Any, **kwargs: Any):
        decorate = register(*args, **kwargs)

        def wrap(fn):
            name = kwargs.get("name") or fn.__name__

            @functools.wraps(fn)
            async def gated(*a: Any, **kw: Any):
                check(name)
                return await fn(*a, **kw)

            return decorate(gated)

        return wrap

    mcp.tool = tool


async def hide_tools(ctx, call_next):
    """Server middleware: drop the tools outside the caller's level from tools/list; every other method passes.

    Uses the MCP SDK 2.3 middleware, which its docs call provisional. If an upgrade breaks it, the tools show again
    but stay refused by the gate, and `test_tools_list_by_level` fails. SDK 2.3 hands back the wire form (a dict);
    the model branch is a fallback for a typed result."""
    result = await call_next(ctx)
    level = current_level.get()
    if ctx.method != "tools/list" or level not in _ALLOWED or result is None:
        return result
    if isinstance(result, dict):
        return {**result, "tools": [t for t in result.get("tools", []) if allowed(level, t["name"])]}
    return result.model_copy(update={"tools": [t for t in result.tools if allowed(level, t.name)]})
