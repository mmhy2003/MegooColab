"""The migration that adds tries, re-sends, system retries and the reason a question went to a person (MC-322)."""

import importlib.util
from pathlib import Path

from sqlalchemy import text

from app.core.db import SessionLocal


def _load_migration():
    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_question_resend.py")
    spec = importlib.util.spec_from_file_location("question_resend", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_auto_start_migration():
    assert _load_migration().down_revision == "0ea821f97cc0"


async def _column(column: str):
    async with SessionLocal() as s:
        return (await s.execute(text(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = 'a2a_questions' AND column_name = :column"
        ), {"column": column})).one()


async def test_counters_are_not_nullable_and_default_to_zero(db):
    for column in ("resends", "system_retries"):
        row = await _column(column)
        assert row.is_nullable == "NO"
        assert row.column_default == "0"


async def test_tries_defaults_to_an_empty_list(db):
    row = await _column("tries")
    assert row.is_nullable == "NO"
    assert "'[]'::jsonb" in row.column_default


async def test_reason_and_resent_by_are_nullable(db):
    for column in ("human_reason", "resent_by_user_id"):
        assert (await _column(column)).is_nullable == "YES"
