"""Portable SQLAlchemy models for bazaar mesh.

The schema deliberately avoids database-specific enums, arrays, and JSON operators. JSON
values are serialized into TEXT columns.
"""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import TypeDecorator


def utcnow() -> datetime:
    return datetime.now(UTC)


class JSONText(TypeDecorator):
    """JSON serialized as TEXT, portable between SQLite and PostgreSQL."""

    impl = Text
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> str | None:
        if value is None:
            return None
        return json.dumps(value, ensure_ascii=False, separators=(",", ":"))

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if value is None or value == "":
            return None
        if isinstance(value, (dict, list)):
            return value
        return json.loads(value)


class Base(DeclarativeBase):
    pass


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    title: Mapped[str] = mapped_column(String(240))
    description: Mapped[str] = mapped_column(Text, default="")
    repo_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    repo_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    workspace_path: Mapped[str | None] = mapped_column(Text, nullable=True)
    current_tag: Mapped[str | None] = mapped_column(String(40), nullable=True)
    working_pr_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    working_pr_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    communication_language: Mapped[str] = mapped_column(String(16), default="ru")
    state: Mapped[str] = mapped_column(String(32), default="open")
    priority_cap: Mapped[int] = mapped_column(Integer, default=100)
    owner_key_hash: Mapped[str] = mapped_column(String(128))
    task_key_hash: Mapped[str] = mapped_column(String(128))
    latest_seq: Mapped[int] = mapped_column(Integer, default=0)
    oracle_budget_usd: Mapped[float] = mapped_column(Float, default=5.0)
    oracle_spent_usd: Mapped[float] = mapped_column(Float, default=0.0)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    closed_by: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        CheckConstraint(
            "state IN ('open','paused','waiting_for_oracle','closed')",
            name="ck_tasks_state",
        ),
        UniqueConstraint("repo_url", name="uq_tasks_repo_url"),
        Index("ix_tasks_state", "state"),
    )

    participants: Mapped[list[Participant]] = relationship(back_populates="task")


class Participant(Base):
    __tablename__ = "participants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_participants_task"), index=True
    )
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32))
    # display_role holds the human-visible specialization for external/managed agents.
    # It is cosmetic only: authorization is always derived from the trusted `role` and `type` fields.
    display_role: Mapped[str | None] = mapped_column(String(120), nullable=True)
    type: Mapped[str] = mapped_column(String(16))
    presence: Mapped[str] = mapped_column(String(16), default="active")
    token_hash: Mapped[str | None] = mapped_column(String(128), nullable=True, unique=True)
    capabilities: Mapped[list[str]] = mapped_column(JSONText, default=list)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    joined_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    version: Mapped[int] = mapped_column(Integer, default=1)

    task: Mapped[Task] = relationship(back_populates="participants")

    __table_args__ = (
        CheckConstraint(
            "type IN ('human','builtin','external')", name="ck_participants_type"
        ),
        CheckConstraint(
            "presence IN ('active','left','absent','kicked')", name="ck_participants_presence"
        ),
        # Trusted authorization role — the only source of permissions.
        # 'upstart' is the permanent deterministic built-in. External agents use 'external'.
        CheckConstraint(
            "role IN ('human','meta','coder','architect','reviewer','tester','critic','upstart','police','renegade','grey_cardinal','external')",
            name="ck_participants_role",
        ),
        Index(
            "uq_active_human",
            "task_id",
            unique=True,
            sqlite_where=text("type = 'human' AND presence = 'active'"),
            postgresql_where=text("type = 'human' AND presence = 'active'"),
        ),
        Index(
            "uq_active_meta",
            "task_id",
            unique=True,
            sqlite_where=text("role = 'meta' AND presence = 'active'"),
            postgresql_where=text("role = 'meta' AND presence = 'active'"),
        ),
        Index(
            "uq_active_coder",
            "task_id",
            unique=True,
            sqlite_where=text("role = 'coder' AND presence = 'active'"),
            postgresql_where=text("role = 'coder' AND presence = 'active'"),
        ),
        Index(
            "uq_police_per_room", "task_id", unique=True,
            sqlite_where=text("role = 'police' AND type = 'builtin'"),
            postgresql_where=text("role = 'police' AND type = 'builtin'"),
        ),
        Index(
            "uq_renegade_per_room", "task_id", unique=True,
            sqlite_where=text("role = 'renegade' AND type = 'builtin'"),
            postgresql_where=text("role = 'renegade' AND type = 'builtin'"),
        ),
        Index(
            "uq_grey_cardinal_per_room", "task_id", unique=True,
            sqlite_where=text("role = 'grey_cardinal' AND type = 'builtin'"),
            postgresql_where=text("role = 'grey_cardinal' AND type = 'builtin'"),
        ),
        # Exactly one upstart per room.
        Index(
            "uq_upstart_per_room",
            "task_id",
            unique=True,
            sqlite_where=text("role = 'upstart'"),
            postgresql_where=text("role = 'upstart'"),
        ),
    )


class PrivateMessage(Base):
    """Messages in a room owner's private conversation with one participant."""

    __tablename__ = "private_messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    participant_id: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    sender_id: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (Index("ix_private_messages_conversation", "task_id", "participant_id", "id"),)


class WorkItem(Base):
    __tablename__ = "work_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    title: Mapped[str] = mapped_column(String(240))
    body: Mapped[str] = mapped_column(Text, default="")
    author_id: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    participant_id: Mapped[int | None] = mapped_column(Integer, ForeignKey("participants.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")
    desired_capabilities: Mapped[list[str]] = mapped_column(JSONText, default=list)
    related_entity_type: Mapped[str | None] = mapped_column(String(64), nullable=True)
    related_entity_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("kind IN ('todo','work','vacancy')", name="ck_work_items_kind"),
        CheckConstraint("status IN ('open','completed','withdrawn','abandoned')", name="ck_work_items_status"),
    )


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_messages_task"), index=True
    )
    participant_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_messages_participant")
    )
    kind: Mapped[str] = mapped_column(String(32), default="chat")
    body: Mapped[str] = mapped_column(Text)
    data: Mapped[dict[str, Any] | None] = mapped_column(JSONText, nullable=True)
    seq: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="uq_messages_task_seq"),
        CheckConstraint(
            "kind IN ('chat','system','release','oracle','decision','question','dispute','agent')",
            name="ck_messages_kind",
        ),
        Index("ix_messages_task_id_id", "task_id", "id"),
    )


class Question(Base):
    __tablename__ = "questions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_questions_task"), index=True
    )
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_questions_author")
    )
    target_type: Mapped[str] = mapped_column(String(24), default="any")
    target_participant_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_questions_target")
    )
    body: Mapped[str] = mapped_column(Text)
    blocking: Mapped[bool] = mapped_column(Boolean, default=False)
    reason: Mapped[str] = mapped_column(Text, default="")
    suggested_answers: Mapped[list[str]] = mapped_column(JSONText, default=list)
    source_message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="SET NULL", name="fk_questions_source_message")
    )
    status: Mapped[str] = mapped_column(String(16), default="open")
    answered_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_questions_answered_by")
    )
    answer_body: Mapped[str | None] = mapped_column(Text, nullable=True)
    answer_message_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("messages.id", ondelete="SET NULL", name="fk_questions_answer_message")
    )
    withdrawn_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_questions_withdrawn_by")
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    delegated_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_questions_delegated_by")
    )
    delegated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seq: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    answered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('open','answered','withdrawn')", name="ck_questions_status"),
        CheckConstraint(
            "target_type IN ('human','meta','any','participant')", name="ck_questions_target_type"
        ),
        Index("ix_questions_task_status", "task_id", "status"),
        Index("ix_questions_task_attention", "task_id", "target_type", "status"),
    )


class Idea(Base):
    __tablename__ = "ideas"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_ideas_task"), index=True
    )
    author_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_ideas_author")
    )
    title: Mapped[str] = mapped_column(String(240))
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open")
    priority: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_ideas_cancelled_by")
    )
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seq: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        CheckConstraint("status IN ('open','cancelled','done')", name="ck_ideas_status"),
        Index("ix_ideas_task_status_priority", "task_id", "status", "priority"),
    )


class Dispute(Base):
    __tablename__ = "disputes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_disputes_task"), index=True
    )
    opened_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_disputes_opened_by")
    )
    subject: Mapped[str] = mapped_column(String(240))
    body: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(16), default="open")
    verdict: Mapped[str | None] = mapped_column(Text, nullable=True)
    verdict_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_disputes_verdict_by")
    )
    verdict_final: Mapped[bool] = mapped_column(Boolean, default=False)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('open','escalated','resolved')", name="ck_disputes_status"),
        Index("ix_disputes_task_status", "task_id", "status"),
    )


class Decision(Base):
    __tablename__ = "decisions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_decisions_task"), index=True
    )
    made_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_decisions_made_by")
    )
    body: Mapped[str] = mapped_column(Text)
    kind: Mapped[str] = mapped_column(String(24), default="operational")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    revoked_by: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_decisions_revoked_by")
    )
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seq: Mapped[int] = mapped_column(Integer)
    version: Mapped[int] = mapped_column(Integer, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        CheckConstraint(
            "kind IN ('human','operational','stop_request')", name="ck_decisions_kind"
        ),
        Index("ix_decisions_task_active", "task_id", "active"),
    )


class OracleCall(Base):
    __tablename__ = "oracle_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_oracle_calls_task"), index=True
    )
    requested_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_oracle_calls_requested_by")
    )
    mode: Mapped[str] = mapped_column(String(24), default="ordinary")
    question: Mapped[str] = mapped_column(Text, default="")
    context_text: Mapped[str] = mapped_column(Text, default="")
    files: Mapped[list[str]] = mapped_column(JSONText, default=list)
    file_count: Mapped[int] = mapped_column(Integer, default=0)
    estimated_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    model: Mapped[str | None] = mapped_column(String(160), nullable=True)
    input_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    seq: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    quota_released: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false")
    quota_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    prior_room_state: Mapped[str | None] = mapped_column(String(24), nullable=True)

    __table_args__ = (
        CheckConstraint("status IN ('pending','running','succeeded','failed')", name="ck_oracle_calls_status"),
        CheckConstraint("mode IN ('ordinary','stop')", name="ck_oracle_calls_mode"),
        Index("ix_oracle_calls_task_id_id", "task_id", "id"),
        Index("ix_oracle_calls_task_created_at", "task_id", "created_at"),
    )


class Release(Base):
    __tablename__ = "releases"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_releases_task"), index=True
    )
    version: Mapped[str] = mapped_column(String(40))
    tag: Mapped[str] = mapped_column(String(40))
    commit_sha: Mapped[str] = mapped_column(String(64))
    summary: Mapped[str] = mapped_column(Text, default="")
    pr_url: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    published_by: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_releases_published_by")
    )
    published_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("task_id", "version", name="uq_releases_task_version"),
        UniqueConstraint("task_id", "tag", name="uq_releases_task_tag"),
        Index("ix_releases_task_id_id", "task_id", "id"),
    )


class AgentConfig(Base):
    __tablename__ = "agent_configs"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_agent_configs_task"), index=True
    )
    role: Mapped[str] = mapped_column(String(16))
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    runtime_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    runtime_interval_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    profile_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), default="openai-compatible")
    model: Mapped[str] = mapped_column(String(160), default="")
    base_url: Mapped[str] = mapped_column(String(1000), default="")
    api_key_env: Mapped[str] = mapped_column(String(120), default="OPENAI_API_KEY")
    temperature: Mapped[float] = mapped_column(Float, default=0.2)
    prompt: Mapped[str] = mapped_column(Text, default="")
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)

    __table_args__ = (
        UniqueConstraint("task_id", "role", name="uq_agent_configs_task_role"),
        CheckConstraint("role IN ('meta','coder','oracle','police','renegade','grey_cardinal')", name="ck_agent_configs_role"),
    )


class Event(Base):
    __tablename__ = "events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_events_task"), index=True
    )
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(64))
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    payload: Mapped[dict[str, Any] | None] = mapped_column(JSONText, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("task_id", "seq", name="uq_events_task_seq"),
        Index("ix_events_task_id_seq", "task_id", "seq"),
    )


class IdempotencyRecord(Base):
    __tablename__ = "idempotency_records"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_idempotency_task"), index=True
    )
    actor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    key: Mapped[str] = mapped_column(String(200))
    endpoint: Mapped[str] = mapped_column(String(200))
    request_hash: Mapped[str] = mapped_column(String(64))
    response_json: Mapped[dict[str, Any]] = mapped_column(JSONText)
    status_code: Mapped[int] = mapped_column(Integer, default=200)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    __table_args__ = (
        UniqueConstraint("task_id", "key", "actor_id", name="uq_idempotency_task_key_actor"),
        Index("ix_idempotency_task_id", "task_id"),
    )


class BrowserSession(Base):
    __tablename__ = "browser_sessions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_browser_sessions_task"), index=True
    )
    participant_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="CASCADE", name="fk_browser_sessions_participant")
    )
    token_hash: Mapped[str] = mapped_column(String(128), unique=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class ManagedAgent(Base):
    __tablename__ = "managed_agents"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(
        String(32), ForeignKey("tasks.id", ondelete="CASCADE", name="fk_managed_agents_task"), index=True
    )
    participant_id: Mapped[int | None] = mapped_column(
        Integer, ForeignKey("participants.id", ondelete="SET NULL", name="fk_managed_agents_participant")
    )
    name: Mapped[str] = mapped_column(String(120))
    role: Mapped[str] = mapped_column(String(32))
    prompt: Mapped[str] = mapped_column(Text, default="")
    profile_id: Mapped[str | None] = mapped_column(String(80), nullable=True)
    provider: Mapped[str] = mapped_column(String(64), default="openai-compatible")
    model: Mapped[str] = mapped_column(String(160), default="")
    base_url: Mapped[str] = mapped_column(String(1000), default="")
    api_key_env: Mapped[str] = mapped_column(String(120), default="OPENAI_API_KEY")
    temperature: Mapped[float] = mapped_column(Float, default=0.2)
    runtime_paused: Mapped[bool] = mapped_column(Boolean, default=False, server_default="0")
    runtime_interval_seconds: Mapped[float | None] = mapped_column(Float, nullable=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    pid: Mapped[int | None] = mapped_column(Integer, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="starting")
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    stopped_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    __table_args__ = (
        CheckConstraint(
            "status IN ('starting','running','stopping','stopped','failed')",
            name="ck_managed_agents_status",
        ),
    )


class PoliceWarning(Base):
    __tablename__ = "police_warnings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    participant_id: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    issued_by: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    reason: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    evicted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    restored_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[int | None] = mapped_column(Integer, ForeignKey("participants.id"), nullable=True)


class PoliceImmunity(Base):
    __tablename__ = "police_immunities"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_id: Mapped[str] = mapped_column(String(32), ForeignKey("tasks.id", ondelete="CASCADE"), index=True)
    participant_id: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    granted_by: Mapped[int] = mapped_column(Integer, ForeignKey("participants.id"))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
