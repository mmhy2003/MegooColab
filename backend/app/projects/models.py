import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    String,
    Text,
    UniqueConstraint,
    false,
    true,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin, TimestampMixin
from app.workflow.models import FinishingOption


class ColumnCategory(StrEnum):
    before = "before"
    working = "working"
    review = "review"
    done = "done"


class ProjectStatus(StrEnum):
    """Finished and archived projects are closed: readable, but every write is refused (409 project_closed)."""

    active = "active"
    finished = "finished"
    archived = "archived"


class PrReview(StrEnum):
    """Who reviews a task's pull request before it is Done (piece 4): nobody, a person, or an agent that merges it."""

    none = "none"
    human = "human"
    agent = "agent"


class RepoProvider(StrEnum):
    github = "github"
    gitlab = "gitlab"
    gitea = "gitea"
    plain = "plain"


DEFAULT_COLUMNS: list[tuple[str, ColumnCategory]] = [
    ("Backlog", ColumnCategory.before),
    ("To Do", ColumnCategory.before),
    ("In Progress", ColumnCategory.working),
    ("In Review", ColumnCategory.review),
    ("Done", ColumnCategory.done),
]


class Project(IdMixin, TimestampMixin, Base):
    __tablename__ = "projects"
    __table_args__ = (CheckConstraint("auto_start_limit BETWEEN 1 AND 10", name="ck_projects_auto_start_limit"),)

    key: Mapped[str] = mapped_column(String(10), unique=True)
    name: Mapped[str] = mapped_column(String(200))
    description: Mapped[str] = mapped_column(Text, default="")
    sprints_enabled: Mapped[bool] = mapped_column(default=True)
    next_task_number: Mapped[int] = mapped_column(default=1)
    next_question_number: Mapped[int] = mapped_column(default=1, server_default="1")
    finishing_option: Mapped[FinishingOption] = mapped_column(
        String(20), default=FinishingOption.pull_request, server_default=FinishingOption.pull_request.value
    )
    pr_review: Mapped[PrReview] = mapped_column(String(10), default=PrReview.none, server_default="none")
    # with an agent review: the reviewing agent; None is the task's own agent in a fresh session
    pr_reviewer_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    # a "changes requested" review or a /fix comment on the task's pull request sends the task back to its agent
    send_back_on_changes_requested: Mapped[bool] = mapped_column(default=False, server_default=false())
    commit_docs_to_repo: Mapped[bool] = mapped_column(default=False, server_default=false())
    # MC-97: a test failing on the start commit, or a flaky one, doesn't stop the finish
    tolerate_known_test_failures: Mapped[bool] = mapped_column(default=True, server_default=true())
    # MC-99: step 1 records a test baseline; new failures are marked during Build
    record_test_baseline: Mapped[bool] = mapped_column(default=True, server_default=true())
    # MC-307: when a sprint task's workflow finishes with merged work, the next To-do card of the sprint starts,
    # on behalf of the manager who turned this on (set on off->on, cleared on on->off); at most auto_start_limit
    # agent cards in progress
    auto_start_next: Mapped[bool] = mapped_column(default=False, server_default=false())
    auto_start_limit: Mapped[int] = mapped_column(default=1, server_default="1")
    auto_start_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="fk_projects_auto_start_by_users")
    )
    status: Mapped[ProjectStatus] = mapped_column(
        String(20), default=ProjectStatus.active, server_default=ProjectStatus.active.value
    )
    created_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))


class ProjectTeam(Base):
    __tablename__ = "project_teams"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), primary_key=True
    )
    team_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="RESTRICT"), primary_key=True, index=True
    )


class ProjectDependency(Base):
    """A project whose code or API this project uses (MC-344)."""

    __tablename__ = "project_dependencies"
    __table_args__ = (
        CheckConstraint("project_id <> depends_on_project_id", name="project_dependencies_not_self_check"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE", name="project_dependencies_project_id_fkey"), primary_key=True
    )
    depends_on_project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE", name="project_dependencies_depends_on_project_id_fkey"),
        primary_key=True,
    )


class BoardColumn(IdMixin, Base):
    __tablename__ = "board_columns"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(100))
    position: Mapped[int]
    category: Mapped[ColumnCategory] = mapped_column(String(20))


class ProjectRepository(IdMixin, TimestampMixin, Base):
    __tablename__ = "project_repositories"

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(200))
    url: Mapped[str] = mapped_column(String(1000))
    provider: Mapped[RepoProvider] = mapped_column(String(20))
    default_branch: Mapped[str] = mapped_column(String(200), default="main")
    # GIT-3: the read-only provider connection used to follow this repository's pull requests
    connection_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("git_connections.id", ondelete="SET NULL"), index=True
    )
    # its own webhook: the secret (made on first use), the webhook MegooColab created on the host, and whether
    # deliveries to its own address arrive (the last one, and whether its signature was wrong)
    webhook_secret_enc: Mapped[str | None] = mapped_column(Text)
    webhook_hook_id: Mapped[str | None] = mapped_column(String(64))
    webhook_last_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    webhook_failing: Mapped[bool] = mapped_column(default=False, server_default=false())


class Label(IdMixin, Base):
    __tablename__ = "labels"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str] = mapped_column(String(50))
    color: Mapped[str] = mapped_column(String(7))
