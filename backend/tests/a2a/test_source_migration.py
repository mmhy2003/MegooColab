"""The migration that adds a question's source, project dependencies and pinned KB documents (MC-344)."""

import importlib.util
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.a2a.models import Question
from app.agents.models import Agent
from app.core.db import SessionLocal
from app.projects.models import ProjectDependency
from tests.factories import make_project


def _load_migration():
    [path] = (Path(__file__).parents[2] / "migrations" / "versions").glob("*_connect_your_ide.py")
    spec = importlib.util.spec_from_file_location("connect_your_ide", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_migration_follows_the_answers_first_migration():
    assert _load_migration().down_revision == "98431e12ba01"


async def _column(table: str, column: str):
    async with SessionLocal() as s:
        return (await s.execute(text(
            "SELECT is_nullable, column_default FROM information_schema.columns "
            "WHERE table_name = :table AND column_name = :column"
        ), {"table": table, "column": column})).one()


async def test_source_is_not_nullable_and_defaults_to_web(db):
    row = await _column("a2a_questions", "source")
    assert row.is_nullable == "NO"
    assert "web" in row.column_default


async def test_backfill_marks_agent_questions(db, client):
    project, manager, _team = await make_project(client, db, "SRC")
    agent = Agent(owner_id=manager.id, name=f"asker-{uuid.uuid4().hex[:4]}", program="claude_code")
    db.add(agent)
    await db.flush()
    pid = uuid.UUID(project["id"])
    from_agent = Question(target_project_id=pid, number=1, title="a", body="a", asked_by_agent_id=agent.id,
                          source="web")
    from_person = Question(target_project_id=pid, number=2, title="p", body="p", asked_by_user_id=manager.id,
                           source="web")
    db.add_all([from_agent, from_person])
    await db.commit()
    await db.execute(text(_load_migration().BACKFILL))
    await db.commit()
    sources = dict((await db.execute(select(Question.number, Question.source))).all())
    assert sources == {1: "agent", 2: "web"}


async def test_pinned_at_and_dependencies_exist(db, client):
    assert (await _column("kb_documents", "pinned_at")).is_nullable == "YES"
    project, _manager, _team = await make_project(client, db, "DEP")
    pid = uuid.UUID(project["id"])
    db.add(ProjectDependency(project_id=pid, depends_on_project_id=pid))
    with pytest.raises(IntegrityError):
        await db.commit()
