"""The migration that adds the auto-start option to projects and the auto-start request table (MC-307)."""

import importlib.util
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal
from tests.factories import make_project, make_user


def _load_migration():
    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_auto_start.py")
    spec = importlib.util.spec_from_file_location("auto_start", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_agent_run_context_migration():
    assert _load_migration().down_revision == "fac1ce4feb51"


async def _column(table: str, column: str):
    async with SessionLocal() as s:
        return (await s.execute(text(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = :table AND column_name = :column"
        ), {"table": table, "column": column})).one()


async def test_the_option_is_not_nullable_and_defaults_to_false(db):
    row = await _column("projects", "auto_start_next")
    assert row.is_nullable == "NO"
    assert "false" in row.column_default


async def test_the_limit_is_not_nullable_and_defaults_to_one(db):
    row = await _column("projects", "auto_start_limit")
    assert row.is_nullable == "NO"
    assert row.column_default == "1"


async def test_the_starter_is_nullable(db):
    row = await _column("projects", "auto_start_by")
    assert row.is_nullable == "YES"


async def test_the_limit_is_checked(client, db):
    await make_project(client, db, "PAY", await make_user(db))
    with pytest.raises(IntegrityError):
        await db.execute(text("UPDATE projects SET auto_start_limit = 0 WHERE key = 'PAY'"))
    await db.rollback()


async def test_the_request_table_has_its_columns(db):
    async with SessionLocal() as s:
        columns = set((await s.execute(text(
            "SELECT column_name FROM information_schema.columns WHERE table_name = 'auto_start_requests'"
        ))).scalars())
    assert columns == {"task_id", "project_id", "state", "created_at", "handled_at"}
    assert (await _column("auto_start_requests", "state")).is_nullable == "NO"
