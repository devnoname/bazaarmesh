"""Pydantic request models and room snapshot serialization."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from .config import ModelProfile
from .models import (
    AgentConfig,
    Decision,
    Dispute,
    Event,
    Idea,
    Message,
    OracleCall,
    Participant,
    Question,
    Release,
    Task,
)
from .permissions import Actor


def iso(value: datetime | None) -> str | None:
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def participant_dict(p: Participant, runtimes: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    runtime = None
    if runtimes:
        runtime = runtimes.get(f"participant:{p.id}") or runtimes.get(p.role)
    return {
        "id": p.id,
        "name": p.name,
        "role": p.role,
        "display_role": p.display_role or (p.role if p.type == "external" else None),
        "type": p.type,
        "presence": p.presence,
        "capabilities": p.capabilities or [],
        "last_seen": iso(p.last_seen),
        "joined_at": iso(p.joined_at),
        "version": p.version,
        "runtime": runtime,
    }


def message_dict(
    m: Message, participants: dict[int, Participant] | None = None
) -> dict[str, Any]:
    author = (participants or {}).get(m.participant_id) if m.participant_id else None
    return {
        "id": m.id,
        "seq": m.seq,
        "kind": m.kind,
        "body": m.body,
        "data": m.data or {},
        "participant_id": m.participant_id,
        "author": participant_dict(author) if author else None,
        "created_at": iso(m.created_at),
    }


def idea_dict(idea: Idea, participants: dict[int, Participant] | None = None) -> dict[str, Any]:
    participants = participants or {}
    author = participants.get(idea.author_id)
    canceller = participants.get(idea.cancelled_by) if idea.cancelled_by else None
    return {
        "id": idea.id,
        "title": idea.title,
        "body": idea.body,
        "status": idea.status,
        "priority": idea.priority,
        "author": participant_dict(author) if author else None,
        "author_id": idea.author_id,
        "cancelled_by": participant_dict(canceller) if canceller else None,
        "cancelled_by_role": canceller.role if canceller else None,
        "cancelled_at": iso(idea.cancelled_at),
        "done_at": iso(idea.done_at),
        "created_at": iso(idea.created_at),
        "updated_at": iso(idea.updated_at),
        "seq": idea.seq,
        "version": idea.version,
    }


def question_dict(
    q: Question, participants: dict[int, Participant] | None = None
) -> dict[str, Any]:
    participants = participants or {}
    author = participants.get(q.author_id)
    target = participants.get(q.target_participant_id) if q.target_participant_id else None
    answerer = participants.get(q.answered_by) if q.answered_by else None
    return {
        "id": q.id,
        "body": q.body,
        "status": q.status,
        "target_type": q.target_type,
        "target_participant_id": q.target_participant_id,
        "target": participant_dict(target) if target else None,
        "author": participant_dict(author) if author else None,
        "author_id": q.author_id,
        "blocking": q.blocking,
        "reason": q.reason,
        "suggested_answers": q.suggested_answers or [],
        "source_message_id": q.source_message_id,
        "answer": q.answer_body,
        "answered_by": participant_dict(answerer) if answerer else None,
        "answer_message_id": q.answer_message_id,
        "withdrawn_by": q.withdrawn_by,
        "withdrawn_at": iso(q.withdrawn_at),
        "delegated_by": q.delegated_by,
        "delegated_at": iso(q.delegated_at),
        "created_at": iso(q.created_at),
        "answered_at": iso(q.answered_at),
        "seq": q.seq,
        "version": q.version,
    }


def dispute_dict(
    d: Dispute, participants: dict[int, Participant] | None = None
) -> dict[str, Any]:
    participants = participants or {}
    opener = participants.get(d.opened_by)
    verdict_by = participants.get(d.verdict_by) if d.verdict_by else None
    return {
        "id": d.id,
        "subject": d.subject,
        "body": d.body,
        "status": d.status,
        "verdict": d.verdict,
        "verdict_by": participant_dict(verdict_by) if verdict_by else None,
        "verdict_final": d.verdict_final,
        "opened_by": participant_dict(opener) if opener else None,
        "opened_by_id": d.opened_by,
        "created_at": iso(d.created_at),
        "updated_at": iso(d.updated_at),
        "resolved_at": iso(d.resolved_at),
        "version": d.version,
    }


def decision_dict(
    d: Decision, participants: dict[int, Participant] | None = None
) -> dict[str, Any]:
    participants = participants or {}
    maker = participants.get(d.made_by)
    revoker = participants.get(d.revoked_by) if d.revoked_by else None
    return {
        "id": d.id,
        "body": d.body,
        "kind": d.kind,
        "active": d.active,
        "made_by": participant_dict(maker) if maker else None,
        "made_by_id": d.made_by,
        "revoked_by": participant_dict(revoker) if revoker else None,
        "created_at": iso(d.created_at),
        "revoked_at": iso(d.revoked_at),
        "seq": d.seq,
        "version": d.version,
    }


def oracle_dict(call: OracleCall | None, task: Task, configured: bool) -> dict[str, Any]:
    data: dict[str, Any] = {
        "configured": configured,
        "budget_usd": task.oracle_budget_usd,
        "spent_usd": round(task.oracle_spent_usd, 6),
        "remaining_usd": round(max(0.0, task.oracle_budget_usd - task.oracle_spent_usd), 6),
    }
    if call:
        data["latest"] = {
            "id": call.id,
            "mode": call.mode,
            "question": call.question,
            "status": call.status,
            "answer": call.answer,
            "error": call.error,
            "files": call.files or [],
            "file_count": call.file_count,
            "estimated_tokens": call.estimated_tokens,
            "estimated_cost_usd": call.estimated_cost_usd,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
            "cost_usd": call.cost_usd,
            "model": call.model,
            "provider": call.provider,
            "created_at": iso(call.created_at),
            "completed_at": iso(call.completed_at),
        }
    return data


def release_dict(r: Release) -> dict[str, Any]:
    return {
        "id": r.id,
        "version": r.version,
        "tag": r.tag,
        "commit_sha": r.commit_sha,
        "summary": r.summary,
        "pr_url": r.pr_url,
        "published_at": iso(r.published_at),
    }


def agent_config_dict(c: AgentConfig) -> dict[str, Any]:
    return {
        "id": c.id,
        "role": c.role,
        "enabled": c.enabled,
        "runtime_paused": c.runtime_paused,
        "runtime_interval_seconds": c.runtime_interval_seconds,
        "profile_id": c.profile_id,
        "provider": c.provider,
        "model": c.model,
        "base_url": c.base_url,
        "api_key_env": c.api_key_env,
        "temperature": c.temperature,
        "prompt": c.prompt,
        "version": c.version,
        "updated_at": iso(c.updated_at),
    }


def event_dict(e: Event) -> dict[str, Any]:
    return {
        "seq": e.seq,
        "type": e.type,
        "actor_id": e.actor_id,
        "entity_type": e.entity_type,
        "entity_id": e.entity_id,
        "payload": e.payload or {},
        "created_at": iso(e.created_at),
    }


# ---------------------------- request schemas ----------------------------


class CreateRoom(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    description: str = ""
    repo_url: str | None = None
    repo_path: str | None = None
    communication_language: str = Field(default="ru", min_length=2, max_length=16)
    oracle_budget_usd: float = Field(default=5.0, ge=0)
    owner_name: str = "Owner"


class CreateRoomResult(BaseModel):
    task: dict[str, Any]
    owner_key: str
    task_key: str
    login_url: str
    task_url: str


class JoinRequest(BaseModel):
    task_key: str
    name: str = Field(min_length=1, max_length=120)
    role: str = Field(default="reviewer", min_length=1, max_length=120)
    capabilities: list[str] = Field(default_factory=list)


class JoinResult(BaseModel):
    token: str
    participant: dict[str, Any]
    task_id: str


class MessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)
    kind: Literal["chat"] = "chat"


class QuestionCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)
    target_type: Literal["human", "meta", "any", "participant"] = "human"
    target_participant_id: int | None = None
    blocking: bool = False
    reason: str = Field(default="", max_length=2000)
    suggested_answers: list[str] = Field(default_factory=list, max_length=8)
    source_message_id: int | None = None

    @field_validator("suggested_answers")
    @classmethod
    def _clean_suggestions(cls, value: list[str]) -> list[str]:
        cleaned = [item.strip()[:500] for item in value if item and item.strip()]
        return cleaned[:8]


class AnswerCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)
    expected_version: int | None = None


class QuestionDelegation(BaseModel):
    expected_version: int | None = None


class IdeaCreate(BaseModel):
    title: str = Field(min_length=1, max_length=240)
    body: str = ""
    priority: int = Field(default=0, ge=0)


class IdeaUpdate(BaseModel):
    expected_version: int | None = None


class DisputeCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=240)
    body: str = ""


class VerdictCreate(BaseModel):
    verdict: str = Field(min_length=1, max_length=20_000)
    expected_version: int | None = None


class DecisionCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20_000)


class ParticipantUpdate(BaseModel):
    presence: Literal["active", "left", "absent", "kicked"]
    expected_version: int | None = None


class RoomStateUpdate(BaseModel):
    state: Literal["open", "paused"]


class WorkingPRUpdate(BaseModel):
    url: str = Field(min_length=1, max_length=1000)
    number: int | None = None


class ReleaseCreate(BaseModel):
    summary: str = Field(min_length=1, max_length=20_000)
    pr_url: str | None = None


class AgentConfigUpdate(BaseModel):
    enabled: bool | None = None
    runtime_paused: bool | None = None
    runtime_interval_seconds: float | None = Field(default=None, ge=0.1, le=3600, allow_inf_nan=False)
    profile_id: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key_env: str | None = None
    temperature: float | None = Field(default=None, ge=0, le=2)
    prompt: str | None = None
    expected_version: int | None = None


class OracleAsk(BaseModel):
    question: str = Field(default="", max_length=20_000)


class OracleFailureAction(BaseModel):
    action: Literal["resume", "retry"]
    note: str = ""


class AgentLaunch(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    role: str = Field(default="reviewer", min_length=1, max_length=120)
    prompt: str = Field(min_length=1, max_length=50_000)
    profile_id: str | None = None
    capabilities: list[str] = Field(default_factory=list)
    temperature: float = Field(default=0.4, ge=0, le=2)


class ManagedAgentUpdate(BaseModel):
    runtime_paused: bool | None = None
    runtime_interval_seconds: float | None = Field(default=None, ge=0.1, le=3600, allow_inf_nan=False)
    expected_version: int | None = None


class StopRequestCreate(BaseModel):
    body: str = Field(default="", max_length=20_000)


class SettingsUpdate(BaseModel):
    communication_language: str | None = Field(default=None, min_length=2, max_length=16)
    oracle_budget_usd: float | None = Field(default=None, ge=0)
    repo_url: str | None = None
    repo_path: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=240)
    description: str | None = None


class TaskSnapshot(BaseModel):
    task: dict[str, Any]
    snapshot_seq: int
    project: dict[str, Any]
    participants: list[dict[str, Any]]
    ideas: list[dict[str, Any]]
    todo: list[dict[str, Any]] = Field(default_factory=list)
    work: list[dict[str, Any]] = Field(default_factory=list)
    vacancies: list[dict[str, Any]] = Field(default_factory=list)
    open_questions: list[dict[str, Any]]
    human_attention: list[dict[str, Any]] = Field(default_factory=list)
    question_history: list[dict[str, Any]] = Field(default_factory=list)
    open_disputes: list[dict[str, Any]]
    active_decisions: list[dict[str, Any]]
    stop_requests: list[dict[str, Any]]
    oracle: dict[str, Any]
    noise: list[dict[str, Any]]
    releases: list[dict[str, Any]] = Field(default_factory=list)
    runtimes: dict[str, Any] = Field(default_factory=dict)
    management: dict[str, Any] = Field(default_factory=dict)


class EntityResult(BaseModel):
    entity: dict[str, Any] | None = None
    seq: int
    message: dict[str, Any] | None = None


class ModelProfileView(BaseModel):
    id: str
    label: str
    provider: str
    model: str
    base_url: str
    api_key_env: str
    configured: bool


def task_dict(task: Task) -> dict[str, Any]:
    return {
        "id": task.id,
        "title": task.title,
        "description": task.description,
        "repo_url": task.repo_url,
        "repo_path": task.repo_path,
        "communication_language": task.communication_language,
        "state": task.state,
        "priority_cap": task.priority_cap,
        "oracle_budget_usd": task.oracle_budget_usd,
        "oracle_spent_usd": round(task.oracle_spent_usd, 6),
        "created_at": iso(task.created_at),
        "updated_at": iso(task.updated_at),
        "closed_at": iso(task.closed_at),
        "closed_by": task.closed_by,
        "latest_seq": task.latest_seq,
        "version": task.version,
        "has_repo": bool(task.repo_url or task.repo_path),
    }


def profile_view(profile: ModelProfile, configured: bool) -> ModelProfileView:
    return ModelProfileView(
        id=profile.id,
        label=profile.label,
        provider=profile.provider,
        model=profile.model,
        base_url=profile.base_url,
        api_key_env=profile.api_key_env,
        configured=configured,
    )
