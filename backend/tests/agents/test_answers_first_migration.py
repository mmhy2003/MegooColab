"""The migration that adds an agent's "answers questions first" (MC-335)."""

import importlib.util
from pathlib import Path

from sqlalchemy import text

from app.core.db import SessionLocal


def _load_migration():
    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_agent_answers_first.py")
    spec = importlib.util.spec_from_file_location("agent_answers_first", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_question_resend_migration():
    assert _load_migration().down_revision == "6f2d771e8c0b"


async def test_answers_first_is_not_nullable_and_defaults_to_false(db):
    async with SessionLocal() as s:
        row = (await s.execute(text(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'agents' AND column_name = 'answers_first'"
        ))).one()
    assert row.is_nullable == "NO"
    assert row.column_default == "false"
