"""The inventory check (MC-255): a runner asks which of its worktrees the server still needs, with its own token."""

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field

from app.auth.deps import bearer_token
from app.auth.models import TokenScope
from app.auth.tokens import resolve_bearer
from app.core.db import DbSession
from app.runner.worktrees import MAX_ITEMS, WorktreeAnswer, WorktreeItem, judge

router = APIRouter(tags=["runner"])


class CheckIn(BaseModel):
    worktrees: list[WorktreeItem] = Field(max_length=MAX_ITEMS)


class CheckOut(BaseModel):
    worktrees: list[WorktreeAnswer]


@router.post("/api/runner/worktrees/check", response_model_exclude_none=True)
async def check_worktrees(body: CheckIn, request: Request, db: DbSession) -> CheckOut:
    """One answer per worktree, in the request's order: needed, released (why and when) or unknown."""
    raw = bearer_token(request)
    resolved = await resolve_bearer(db, raw, scope=TokenScope.runner) if raw else None
    if resolved is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "unauthorized")
    return CheckOut(worktrees=await judge(db, resolved[0], body.worktrees))
