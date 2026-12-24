"""Agent-to-agent questions (BRD §6.6): a question is addressed to a project, not a person."""

import uuid
from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.mutable import MutableList
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, IdMixin


class QuestionStatus(StrEnum):
    queued = "queued"  # waiting for a runner
    routed = "routed"  # an answering run is queued or running
    draft = "draft"  # waiting for the answering agent's owner
    needs_human = "needs_human"  # routing gave up
    answered = "answered"
    withdrawn = "withdrawn"


OPEN_STATUSES = (QuestionStatus.queued, QuestionStatus.routed, QuestionStatus.draft, QuestionStatus.needs_human)


class HumanReason(StrEnum):
    all_tried = "all_tried"  # every agent it could go to has tried
    tries_used = "tries_used"  # MAX_ATTEMPTS tries in this round
    system_retries_used = "system_retries_used"  # the runner kept dropping the run
    no_agent = "no_agent"  # after a try, a system retry or a re-send, no bound agent is left


TRY_OUTCOMES = ("failed", "no_answer", "stopped", "rejected", "violation")


class Question(IdMixin, Base):
    __tablename__ = "a2a_questions"
    __table_args__ = (
        UniqueConstraint("target_project_id", "number", name="a2a_questions_target_project_id_number_key"),
        Index("ix_a2a_questions_status_created", "status", "created_at"),
    )

    target_project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("projects.id", ondelete="CASCADE"))
    number: Mapped[int]
    from_task_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tasks.id", ondelete="SET NULL"), index=True)
    asked_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    asked_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    # who the asker wants to answer: one agent, or a program's agents (neither: any free agent), and whether the
    # question waits for them (prefer_only) or lets another agent answer when they're busy or offline
    prefer_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    prefer_program: Mapped[str | None] = mapped_column(String(20))
    prefer_only: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    title: Mapped[str] = mapped_column(String(200))
    body: Mapped[str] = mapped_column(Text)
    context: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[QuestionStatus] = mapped_column(String(20), default=QuestionStatus.queued)
    answer_md: Mapped[str | None] = mapped_column(Text)
    citations: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    answer_source: Mapped[str | None] = mapped_column(String(10))
    # where it was asked: agent (a run asking for its task), web (the web app), ide (a personal token over MCP,
    # outside a run)
    source: Mapped[str] = mapped_column(String(10), default="web", server_default="web")
    answered_by_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    answered_by_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    draft_md: Mapped[str | None] = mapped_column(Text)
    draft_citations: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    draft_agent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("agents.id", ondelete="SET NULL"))
    reject_reason: Mapped[str | None] = mapped_column(String(500))
    redacted: Mapped[bool] = mapped_column(default=False)
    tried_agent_ids: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(default=0)
    # one {"agent_id", "outcome", "reason", "detail", "counted"} per ended run of the current round: a try (outcome
    # in TRY_OUTCOMES, kept with tried_agent_ids) or a system retry (outcome "system", counted false); an entry
    # without "counted" is a try
    tries: Mapped[list] = mapped_column(
        MutableList.as_mutable(JSONB), default=list, server_default=text("'[]'::jsonb")
    )
    human_reason: Mapped[str | None] = mapped_column(String(30))  # HumanReason while with a person
    resends: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # never reset
    system_retries: Mapped[int] = mapped_column(default=0, server_default=text("0"))  # in the current round
    resent_by_user_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL", name="a2a_questions_resent_by_user_id_fkey")
    )
    kb_document_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("kb_documents.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    waiting_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))  # NOT-1, once
    # asked as a follow-up to an earlier question of the same task (or chat) and target project
    follow_up_of_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("a2a_questions.id", ondelete="SET NULL", name="a2a_questions_follow_up_of_id_fkey")
    )
    # the asking task can't go on without this answer: it waits for it, then its agent picks up again
    wait: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    # when the answer was put in front of the asking agent (a prompt or a resume text), so it is given once
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # the asking task's people were told: the question went to a person / the answer is slow (once each)
    asker_human_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    asker_slow_notified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
