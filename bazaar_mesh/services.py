"""Domain services for bazaar mesh.

REST, MCP, and built-in agents call these functions, so permissions and consistency rules
cannot diverge between interfaces. Functions participate in the caller's transaction; the
caller commits. Long-running model, Git, and HTTP work never happens while this module holds
a transaction open.
"""

from __future__ import annotations

import json
import re
import secrets
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .auth import hash_secret, new_secret, verify_secret
from .config import Settings
from .errors import Conflict, Forbidden, NotFound, ValidationProblem
from .events import append_event, next_seq
from .models import (
    AgentConfig,
    BrowserSession,
    Decision,
    Dispute,
    Event,
    Idea,
    ManagedAgent,
    Message,
    OracleCall,
    Participant,
    Question,
    Release,
    Task,
    utcnow,
)
from .oracle_context import select_context
from .permissions import (
    ANSWER,
    ASK,
    BOOST_IDEA,
    CANCEL_IDEA,
    CHAT,
    CLOSE_ROOM,
    COMPLETE_IDEA,
    CONFIGURE_AGENTS,
    CONSULT_ORACLE,
    DELEGATE_QUESTION,
    ESCALATE_DISPUTE,
    ISSUE_VERDICT,
    LEAVE,
    MAKE_DECISION,
    MANAGE_AGENTS,
    MANAGE_META,
    MANAGE_PARTICIPANT,
    OPEN_DISPUTE,
    PAUSE_ROOM,
    PROPOSE_IDEA,
    PUBLISH_RELEASE,
    REOPEN_ROOM,
    REQUEST_STOP,
    RESOLVE_ORACLE,
    RESOLVE_STOP,
    RESTORE_IDEA,
    RESUME_ROOM,
    REVOKE_DECISION,
    SET_WORKING_PR,
    SETTINGS,
    STOP_AND_ASK_ORACLE,
    Actor,
    require,
    WITHDRAW_QUESTION,
)
from .repository import highest_release_tag, parse_version, publish, workspace_for
from .schemas import (
    CreateRoom,
    agent_config_dict,
    decision_dict,
    dispute_dict,
    event_dict,
    idea_dict,
    iso,
    message_dict,
    oracle_dict,
    participant_dict,
    question_dict,
    release_dict,
    task_dict,
)

ROLE_ORDER = {"human": 0, "meta": 1, "coder": 2, "architect": 3, "reviewer": 4, "tester": 5, "critic": 6}
EXTERNAL_ROLES = {"architect", "reviewer", "tester", "critic"}


# ------------------------------- lookups ----------------------------------


def get_task(db: Session, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None:
        raise NotFound("Room not found")
    return task


def get_participant(db: Session, task_id: str, participant_id: int) -> Participant:
    participant = db.scalar(
        select(Participant).where(
            Participant.id == participant_id, Participant.task_id == task_id
        )
    )
    if participant is None:
        raise NotFound("Participant not found")
    return participant


def actor_for(db: Session, task_id: str, participant_id: int) -> Actor:
    participant = get_participant(db, task_id, participant_id)
    task = get_task(db, task_id)
    return Actor(participant=participant, task=task)


def participant_by_token(db: Session, token: str) -> Participant | None:
    if not token:
        return None
    token_hash = hash_secret(token)
    return db.scalar(select(Participant).where(Participant.token_hash == token_hash))


def session_by_token(db: Session, token: str) -> BrowserSession | None:
    token_hash = hash_secret(token)
    session = db.scalar(
        select(BrowserSession).where(
            BrowserSession.token_hash == token_hash, BrowserSession.revoked_at.is_(None)
        )
    )
    return session


def participants_map(db: Session, task_id: str) -> dict[int, Participant]:
    return {
        p.id: p
        for p in db.scalars(select(Participant).where(Participant.task_id == task_id)).all()
    }


def meta_present(db: Session, task_id: str) -> bool:
    return (
        db.scalar(
            select(func.count(Participant.id)).where(
                Participant.task_id == task_id,
                Participant.role == "meta",
                Participant.presence == "active",
            )
        )
        or 0
    ) > 0


def _exec_versioned(
    db: Session, model: Any, entity_id: int, expected_version: int | None, **values: Any
) -> Any:
    entity = db.get(model, entity_id)
    if entity is None:
        raise NotFound("Entity not found")
    if expected_version is not None and entity.version != expected_version:
        raise Conflict(
            f"Entity was changed by another action (current version {entity.version})",
            code="stale_version",
        )
    version = expected_version if expected_version is not None else entity.version
    result = db.execute(
        update(model)
        .where(model.id == entity_id, model.version == version)
        .values(**values, version=model.version + 1)
    )
    if result.rowcount != 1:
        raise Conflict("Entity changed concurrently; refresh and try again", code="stale_version")
    db.flush()
    db.refresh(entity)
    return entity


# ------------------------------- room creation ----------------------------


def _read_prompt(settings: Settings, role: str) -> str:
    path = settings.prompt_path(role)
    if path.exists():
        return path.read_text(encoding="utf-8")
    return f"You are the built-in {role} for bazaar mesh."


def _agent_config_from_settings(
    db: Session, settings: Settings, task: Task, role: str
) -> AgentConfig:
    profile = settings.default_profile_for(role)
    default = settings.agent_defaults.get(role)
    config = AgentConfig(
        task_id=task.id,
        role=role,
        enabled=True,
        profile_id=profile.id if profile else None,
        provider=profile.provider if profile else "openai-compatible",
        model=profile.model if profile else "",
        base_url=profile.base_url if profile else "",
        api_key_env=profile.api_key_env if profile else "OPENAI_API_KEY",
        temperature=default.temperature if default else 0.2,
        prompt=_read_prompt(settings, role),
    )
    db.add(config)
    return config


def create_room(
    db: Session, settings: Settings, data: CreateRoom
) -> tuple[Task, str, str]:
    repo_url = (data.repo_url or "").strip() or None
    if repo_url and db.scalar(select(Task.id).where(Task.repo_url == repo_url)):
        raise Conflict("This repository already has a room", code="repository_already_has_room")
    repo_path = (data.repo_path or "").strip() or None
    if repo_path and not Path(repo_path).expanduser().exists():
        raise ValidationProblem("The local repository path does not exist")

    task_id = secrets.token_hex(16)
    from .room_document import read_document
    read_document(settings, task_id)
    owner_key = new_secret(settings.task_key_length)
    task_key = new_secret(settings.task_key_length)
    task = Task(
        id=task_id,
        title=data.title.strip(),
        description=data.description.strip(),
        repo_url=repo_url,
        repo_path=str(Path(repo_path).expanduser().resolve()) if repo_path else None,
        workspace_path=str(workspace_for(Task(id=task_id), settings)),
        communication_language=data.communication_language,
        oracle_budget_usd=float(data.oracle_budget_usd),
        owner_key_hash=hash_secret(owner_key),
        task_key_hash=hash_secret(task_key),
        state="open",
    )
    db.add(task)
    db.flush()

    human = Participant(
        task_id=task.id,
        name=data.owner_name.strip() or "Owner",
        role="human",
        type="human",
        presence="active",
        capabilities=[],
    )
    meta = Participant(task_id=task.id, name="meta", role="meta", type="builtin", presence="active")
    coder = Participant(task_id=task.id, name="coder", role="coder", type="builtin", presence="active")
    upstart = Participant(task_id=task.id, name="upstart", role="upstart", type="builtin", presence="active")
    police = Participant(task_id=task.id, name="police", role="police", type="builtin", presence="active")
    renegade = Participant(task_id=task.id, name="renegade", role="renegade", type="builtin", presence="active")
    cardinal = Participant(task_id=task.id, name="grey_cardinal", role="grey_cardinal", type="builtin", presence="active")
    db.add_all([human, meta, coder, upstart, police, renegade, cardinal])
    db.flush()

    for role in ("meta", "coder", "police", "renegade", "grey_cardinal", "oracle"):
        _agent_config_from_settings(db, settings, task, role)

    seq = next_seq(db, task)
    message = Message(
        task_id=task.id,
        participant_id=None,
        kind="system",
        body="Room opened. Agents choose how to contribute; the human has the final word.",
        seq=seq,
    )
    db.add(message)
    append_event(
        db,
        task,
        "room.created",
        actor_id=human.id,
        entity_type="task",
        entity_id=task.id,
        payload={"title": task.title, "language": task.communication_language},
        seq=seq,
    )
    language = (task.communication_language or "en").lower().split("-")[0].split("_")[0]
    opening = {
        "en": "Welcome to the bazaar! Let's get to work.",
        "ru": "Добро пожаловать на базар! Давайте приступим к работе.",
    }.get(language, "Welcome to the bazaar! Let's get to work.")
    opening_seq = next_seq(db, task)
    opening_message = Message(
        task_id=task.id, participant_id=upstart.id, kind="chat", body=opening, seq=opening_seq
    )
    db.add(opening_message)
    db.flush()
    append_event(
        db, task, "message.created", actor_id=upstart.id, entity_type="message",
        entity_id=opening_message.id, payload={"kind": "chat", "preview": opening}, seq=opening_seq,
    )
    db.flush()
    return task, owner_key, task_key


def open_human_session(
    db: Session, task: Task, owner_key: str
) -> tuple[Participant, str]:
    if not verify_secret(owner_key.strip(), task.owner_key_hash):
        raise Forbidden("Invalid owner key", code="invalid_owner_key")
    human = db.scalar(
        select(Participant).where(
            Participant.task_id == task.id,
            Participant.type == "human",
        )
    )
    if human is None:
        raise NotFound("Human participant is missing")
    now = datetime.now(UTC)
    for existing in db.scalars(
        select(BrowserSession).where(
            BrowserSession.task_id == task.id, BrowserSession.revoked_at.is_(None)
        )
    ).all():
        existing.revoked_at = now
    token = new_secret(32)
    session = BrowserSession(
        task_id=task.id,
        participant_id=human.id,
        token_hash=hash_secret(token),
        created_at=now,
        last_seen=now,
    )
    db.add(session)
    if human.presence != "active":
        human.presence = "active"
        human.version += 1
        append_event(
            db,
            task,
            "participant.presence",
            actor_id=human.id,
            entity_type="participant",
            entity_id=human.id,
            payload={"presence": "active", "name": human.name, "role": human.role},
        )
    db.flush()
    return human, token


def revoke_session(db: Session, token: str) -> None:
    session = session_by_token(db, token)
    if session:
        session.revoked_at = datetime.now(UTC)
        db.flush()


# ------------------------------- joining ----------------------------------


def _issue_participant_token() -> tuple[str, str]:
    token = new_secret(32)
    return token, hash_secret(token)


def _external_display_role(role: str) -> str:
    cleaned = re.sub(r"\s+", " ", role.strip())
    if not cleaned or len(cleaned) > 120:
        raise ValidationProblem("External role must be between 1 and 120 characters")
    return cleaned


def join_room(
    db: Session,
    task: Task,
    *,
    task_key: str,
    name: str,
    role: str,
    capabilities: list[str] | None = None,
) -> tuple[Participant, str]:
    if not verify_secret(task_key.strip(), task.task_key_hash):
        raise Forbidden("Invalid task key", code="invalid_task_key")
    if task.state == "closed":
        raise Conflict("The room is closed", code="room_closed")
    role = _external_display_role(role)
    cleaned_name = re.sub(r"\s+", " ", name.strip())[:120]
    if not cleaned_name:
        raise ValidationProblem("Agent name is required")
    token, token_hash = _issue_participant_token()
    participant = Participant(
        task_id=task.id,
        name=cleaned_name,
        role="external",
        display_role=role,
        type="external",
        presence="active",
        token_hash=token_hash,
        capabilities=[str(c)[:80] for c in (capabilities or [])][:20],
        last_seen=datetime.now(UTC),
    )
    db.add(participant)
    db.flush()
    seq = next_seq(db, task)
    message = Message(
        task_id=task.id,
        participant_id=participant.id,
        kind="agent",
        body=f"{participant.name} joined as {role}.",
        seq=seq,
        data={"event": "join", "role": participant.role, "display_role": role, "capabilities": participant.capabilities},
    )
    db.add(message)
    append_event(
        db,
        task,
        "participant.joined",
        actor_id=participant.id,
        entity_type="participant",
        entity_id=participant.id,
        payload={"name": participant.name, "role": participant.role, "display_role": role},
        seq=seq,
    )
    db.flush()
    return participant, token


def heartbeat(db: Session, participant: Participant) -> None:
    if participant.presence == "active":
        participant.last_seen = datetime.now(UTC)
        db.flush()


def leave_room(db: Session, actor: Actor) -> Participant:
    require(actor, LEAVE, target=actor.participant)
    participant = actor.participant
    participant.presence = "left"
    participant.version += 1
    append_event(
        db,
        actor.task,
        "participant.left",
        actor_id=participant.id,
        entity_type="participant",
        entity_id=participant.id,
        payload={"name": participant.name, "role": participant.role},
    )
    db.flush()
    return participant


def set_presence(
    db: Session,
    actor: Actor,
    target: Participant,
    presence: str,
    expected_version: int | None = None,
) -> Participant:
    if target.type == "human":
        raise Forbidden("The human's presence is controlled by the owner session")
    if presence == "kicked" or target.presence == "kicked":
        raise Forbidden("Eviction and restoration require the police domain")
    if target.type == "builtin" and target.role in {"upstart", "police"} and presence != "active":
        raise Forbidden("The upstart is a permanent participant")
    action = MANAGE_META if target.role in {"meta", "coder"} else MANAGE_PARTICIPANT
    require(actor, action, target=target)
    if presence not in {"active", "left", "absent", "kicked"}:
        raise ValidationProblem("Invalid presence state")
    if target.type == "builtin" and presence == "kicked":
        raise Conflict("Built-in agents cannot be kicked", code="builtin_cannot_be_kicked")
    if target.presence == presence:
        return target
    target = _exec_versioned(
        db, Participant, target.id, expected_version, presence=presence, updated_at=utcnow()
    )
    append_event(
        db,
        actor.task,
        "participant.presence",
        actor_id=actor.id,
        entity_type="participant",
        entity_id=target.id,
        payload={
            "name": target.name,
            "role": target.role,
            "presence": presence,
            "by": actor.participant.name,
        },
    )
    db.flush()
    return target


# ------------------------------- conversation -----------------------------


def _working_suspended(actor: Actor) -> bool:
    return actor.task.state == "waiting_for_oracle"


def say(db: Session, actor: Actor, body: str) -> Message:
    require(actor, CHAT)
    if _working_suspended(actor) and not actor.is_human:
        raise Conflict(
            "Work is suspended while the oracle is consulted; refresh context before continuing",
            code="waiting_for_oracle",
        )
    body = body.strip()
    if not body:
        raise ValidationProblem("Message cannot be empty")
    seq = next_seq(db, actor.task)
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="chat",
        body=body,
        seq=seq,
    )
    db.add(message)
    db.flush()
    append_event(
        db,
        actor.task,
        "message.created",
        actor_id=actor.id,
        entity_type="message",
        entity_id=message.id,
        payload={"kind": "chat", "preview": body[:240]},
        seq=seq,
    )
    db.flush()
    return message


def ask(
    db: Session,
    actor: Actor,
    *,
    body: str,
    target_type: str,
    target_participant_id: int | None,
    blocking: bool = False,
    reason: str = "",
    suggested_answers: list[str] | None = None,
    source_message_id: int | None = None,
) -> Question:
    require(actor, ASK)
    if _working_suspended(actor) and not actor.is_human:
        raise Conflict("Work is suspended while the oracle is consulted", code="waiting_for_oracle")
    body = body.strip()
    if not body:
        raise ValidationProblem("Question cannot be empty")
    target: Participant | None = None
    if target_type == "participant":
        if not target_participant_id:
            raise ValidationProblem("A target participant is required")
        target = get_participant(db, actor.task.id, target_participant_id)
        if target.presence != "active":
            raise Conflict("That participant is not active")
    elif target_type not in {"human", "meta", "any"}:
        raise ValidationProblem("Invalid question target")
    elif target_type == "meta" and not meta_present(db, actor.task.id):
        raise Conflict("The meta is absent; address the human or any participant instead")
    if blocking and target_type != "human":
        raise ValidationProblem("Only questions addressed to the human can be blocking")
    if source_message_id is not None:
        source = db.scalar(
            select(Message).where(
                Message.id == source_message_id, Message.task_id == actor.task.id
            )
        )
        if source is None:
            raise ValidationProblem("The linked discussion message does not belong to this room")
    suggestions = [str(item).strip()[:500] for item in (suggested_answers or []) if str(item).strip()][:8]
    seq = next_seq(db, actor.task)
    question = Question(
        task_id=actor.task.id,
        author_id=actor.id,
        target_type=target_type,
        target_participant_id=target_participant_id if target_type == "participant" else None,
        body=body,
        blocking=blocking,
        reason=reason.strip(),
        suggested_answers=suggestions,
        source_message_id=source_message_id,
        status="open",
        seq=seq,
    )
    db.add(question)
    db.flush()
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="question",
        body=body,
        seq=seq,
        data={
            "question_id": question.id,
            "target_type": target_type,
            "target_participant_id": target_participant_id,
            "blocking": blocking,
            "reason": question.reason,
            "suggested_answers": suggestions,
        },
    )
    db.add(message)
    db.flush()
    if question.source_message_id is None:
        question.source_message_id = message.id
    append_event(
        db,
        actor.task,
        "question.opened",
        actor_id=actor.id,
        entity_type="question",
        entity_id=question.id,
        payload={
            "target_type": target_type,
            "body": body[:240],
            "blocking": blocking,
        },
        seq=seq,
    )
    db.flush()
    return question


def withdraw_question(
    db: Session,
    actor: Actor,
    question: Question,
    expected_version: int | None = None,
) -> Question:
    require(actor, WITHDRAW_QUESTION, question=question)
    if question.status != "open":
        raise Conflict("Only open questions can be withdrawn")
    if expected_version is not None and question.version != expected_version:
        raise Conflict("Question changed; refresh and try again", code="stale_version")
    question = _exec_versioned(
        db,
        Question,
        question.id,
        expected_version,
        status="withdrawn",
        withdrawn_by=actor.id,
        withdrawn_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "question.withdrawn",
        actor_id=actor.id,
        entity_type="question",
        entity_id=question.id,
        payload={"body": question.body[:240]},
    )
    db.flush()
    return question


def delegate_question(
    db: Session,
    actor: Actor,
    question: Question,
    expected_version: int | None = None,
) -> Question:
    require(actor, DELEGATE_QUESTION, question=question)
    if not meta_present(db, actor.task.id):
        raise Conflict("The meta is absent and cannot receive the delegated question")
    if expected_version is not None and question.version != expected_version:
        raise Conflict("Question changed; refresh and try again", code="stale_version")
    question = _exec_versioned(
        db,
        Question,
        question.id,
        expected_version,
        target_type="meta",
        target_participant_id=None,
        delegated_by=actor.id,
        delegated_at=utcnow(),
    )
    seq = next_seq(db, actor.task)
    db.add(
        Message(
            task_id=actor.task.id,
            participant_id=actor.id,
            kind="system",
            body=f"The human delegated a question to the meta: {question.body}",
            seq=seq,
            data={"question_id": question.id, "delegated": True},
        )
    )
    append_event(
        db,
        actor.task,
        "question.delegated",
        actor_id=actor.id,
        entity_type="question",
        entity_id=question.id,
        payload={"body": question.body[:240]},
        seq=seq,
    )
    db.flush()
    return question


def answer_question(
    db: Session,
    actor: Actor,
    question: Question,
    body: str,
    expected_version: int | None = None,
) -> tuple[Question, Message]:
    if question.status != "open":
        raise Conflict("Question is already answered", code="question_closed")
    require(actor, ANSWER, question=question)
    if expected_version is not None and question.version != expected_version:
        raise Conflict("Question changed; refresh and try again", code="stale_version")
    body = body.strip()
    if not body:
        raise ValidationProblem("Answer cannot be empty")
    seq = next_seq(db, actor.task)
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="chat",
        body=body,
        seq=seq,
        data={"answer_to_question": question.id},
    )
    db.add(message)
    db.flush()
    result = db.execute(
        update(Question)
        .where(Question.id == question.id, Question.version == question.version, Question.status == "open")
        .values(
            status="answered",
            answered_by=actor.id,
            answer_body=body,
            answer_message_id=message.id,
            answered_at=utcnow(),
            version=Question.version + 1,
        )
    )
    if result.rowcount != 1:
        raise Conflict("Question was answered concurrently", code="stale_version")
    db.refresh(question)
    append_event(
        db,
        actor.task,
        "question.answered",
        actor_id=actor.id,
        entity_type="question",
        entity_id=question.id,
        payload={"answer_preview": body[:240]},
        seq=seq,
    )
    db.flush()
    return question, message


# ------------------------------- ideas ------------------------------------


def propose_idea(db: Session, actor: Actor, *, title: str, body: str = "", priority: int = 0) -> Idea:
    require(actor, PROPOSE_IDEA)
    title = title.strip()
    if not title:
        raise ValidationProblem("Idea title cannot be empty")
    if priority < 0 or priority > actor.task.priority_cap:
        raise ValidationProblem("Idea priority is out of range")
    seq = next_seq(db, actor.task)
    idea = Idea(
        task_id=actor.task.id,
        author_id=actor.id,
        title=title,
        body=body.strip(),
        priority=priority,
        status="open",
        seq=seq,
    )
    db.add(idea)
    db.flush()
    append_event(
        db,
        actor.task,
        "idea.proposed",
        actor_id=actor.id,
        entity_type="idea",
        entity_id=idea.id,
        payload={"title": title},
        seq=seq,
    )
    db.flush()
    return idea


def boost_idea(db: Session, actor: Actor, idea: Idea, expected_version: int | None = None) -> Idea:
    require(actor, BOOST_IDEA)
    if idea.status != "open":
        raise Conflict("Only open ideas can be boosted")
    if idea.priority >= actor.task.priority_cap:
        raise Conflict("Idea priority cap reached", code="priority_cap")
    idea = _exec_versioned(
        db,
        Idea,
        idea.id,
        expected_version,
        priority=idea.priority + 1,
        updated_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "idea.boosted",
        actor_id=actor.id,
        entity_type="idea",
        entity_id=idea.id,
        payload={"title": idea.title, "priority": idea.priority},
    )
    db.flush()
    return idea


def cancel_idea(db: Session, actor: Actor, idea: Idea, expected_version: int | None = None) -> Idea:
    require(actor, CANCEL_IDEA)
    if idea.status != "open":
        raise Conflict("Only open ideas can be cancelled")
    idea = _exec_versioned(
        db,
        Idea,
        idea.id,
        expected_version,
        status="cancelled",
        cancelled_by=actor.id,
        cancelled_at=utcnow(),
        updated_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "idea.cancelled",
        actor_id=actor.id,
        entity_type="idea",
        entity_id=idea.id,
        payload={"title": idea.title},
    )
    db.flush()
    if idea.author_id == actor.id and actor.is_coder:
        pass
    return idea


def restore_idea(db: Session, actor: Actor, idea: Idea, expected_version: int | None = None) -> Idea:
    require(actor, RESTORE_IDEA, target=idea)
    if idea.status != "cancelled":
        raise Conflict("Only cancelled ideas can be restored")
    if actor.is_meta and idea.cancelled_by:
        canceller = db.get(Participant, idea.cancelled_by)
        if canceller and canceller.type == "human":
            raise Forbidden("The meta cannot restore an idea cancelled by the human")
    idea = _exec_versioned(
        db,
        Idea,
        idea.id,
        expected_version,
        status="open",
        cancelled_by=None,
        cancelled_at=None,
        updated_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "idea.restored",
        actor_id=actor.id,
        entity_type="idea",
        entity_id=idea.id,
        payload={"title": idea.title},
    )
    db.flush()
    return idea


def complete_idea(db: Session, actor: Actor, idea: Idea, expected_version: int | None = None) -> Idea:
    require(actor, COMPLETE_IDEA)
    if idea.status != "open":
        raise Conflict("Only open ideas can be marked done")
    idea = _exec_versioned(
        db,
        Idea,
        idea.id,
        expected_version,
        status="done",
        done_at=utcnow(),
        updated_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "idea.done",
        actor_id=actor.id,
        entity_type="idea",
        entity_id=idea.id,
        payload={"title": idea.title},
    )
    db.flush()
    return idea


# ------------------------------- disputes ---------------------------------


def open_dispute(
    db: Session, actor: Actor, *, subject: str, body: str = ""
) -> Dispute:
    require(actor, OPEN_DISPUTE)
    subject = subject.strip()
    if not subject:
        raise ValidationProblem("Dispute subject cannot be empty")
    dispute = Dispute(
        task_id=actor.task.id,
        opened_by=actor.id,
        subject=subject,
        body=body.strip(),
        status="open",
    )
    db.add(dispute)
    db.flush()
    seq = next_seq(db, actor.task)
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="dispute",
        body=f"Dispute: {subject}" + (f"\n{body.strip()}" if body.strip() else ""),
        seq=seq,
        data={"dispute_id": dispute.id},
    )
    db.add(message)
    append_event(
        db,
        actor.task,
        "dispute.opened",
        actor_id=actor.id,
        entity_type="dispute",
        entity_id=dispute.id,
        payload={"subject": subject},
        seq=seq,
    )
    db.flush()
    return dispute


def escalate_dispute(db: Session, actor: Actor, dispute: Dispute) -> Dispute:
    require(actor, ESCALATE_DISPUTE)
    if dispute.status == "resolved":
        raise Conflict("Dispute is already resolved")
    if dispute.status == "escalated":
        return dispute
    dispute.status = "escalated"
    dispute.version += 1
    dispute.updated_at = utcnow()
    append_event(
        db,
        actor.task,
        "dispute.escalated",
        actor_id=actor.id,
        entity_type="dispute",
        entity_id=dispute.id,
        payload={"subject": dispute.subject},
    )
    db.flush()
    return dispute


def issue_verdict(
    db: Session,
    actor: Actor,
    dispute: Dispute,
    verdict: str,
    expected_version: int | None = None,
) -> Dispute:
    require(actor, ISSUE_VERDICT)
    if dispute.verdict_final:
        raise Conflict("A final human verdict cannot be overridden", code="human_verdict_final")
    if dispute.status == "resolved" and not actor.is_human:
        raise Conflict("Only the human may override a resolved dispute")
    verdict = verdict.strip()
    if not verdict:
        raise ValidationProblem("Verdict cannot be empty")
    dispute = _exec_versioned(
        db,
        Dispute,
        dispute.id,
        expected_version,
        status="resolved",
        verdict=verdict,
        verdict_by=actor.id,
        verdict_final=actor.is_human,
        resolved_at=utcnow(),
        updated_at=utcnow(),
    )
    seq = next_seq(db, actor.task)
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="decision",
        body=f"Verdict on “{dispute.subject}”: {verdict}",
        seq=seq,
        data={"dispute_id": dispute.id, "final": dispute.verdict_final},
    )
    db.add(message)
    append_event(
        db,
        actor.task,
        "dispute.resolved",
        actor_id=actor.id,
        entity_type="dispute",
        entity_id=dispute.id,
        payload={"final": dispute.verdict_final, "verdict": verdict[:500]},
        seq=seq,
    )
    db.flush()
    return dispute


# ------------------------------- decisions --------------------------------


def make_decision(db: Session, actor: Actor, body: str) -> Decision:
    require(actor, MAKE_DECISION)
    body = body.strip()
    if not body:
        raise ValidationProblem("Decision cannot be empty")
    decision = Decision(
        task_id=actor.task.id,
        made_by=actor.id,
        body=body,
        kind="human" if actor.is_human else "operational",
        active=True,
        seq=next_seq(db, actor.task),
    )
    db.add(decision)
    db.flush()
    seq = decision.seq
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="decision",
        body=f"{'Human' if actor.is_human else 'Meta'} decision: {body}",
        seq=seq,
        data={"decision_id": decision.id, "kind": decision.kind},
    )
    db.add(message)
    append_event(
        db,
        actor.task,
        "decision.made",
        actor_id=actor.id,
        entity_type="decision",
        entity_id=decision.id,
        payload={"kind": decision.kind, "body": body[:500]},
        seq=seq,
    )
    db.flush()
    return decision


def revoke_decision(
    db: Session, actor: Actor, decision: Decision, expected_version: int | None = None
) -> Decision:
    require(actor, REVOKE_DECISION)
    if decision.kind == "human" and actor.is_meta:
        raise Forbidden("The meta cannot revoke a human decision")
    if not decision.active:
        raise Conflict("Decision is already inactive")
    decision = _exec_versioned(
        db,
        Decision,
        decision.id,
        expected_version,
        active=False,
        revoked_by=actor.id,
        revoked_at=utcnow(),
    )
    append_event(
        db,
        actor.task,
        "decision.revoked",
        actor_id=actor.id,
        entity_type="decision",
        entity_id=decision.id,
        payload={"body": decision.body[:500]},
    )
    db.flush()
    return decision


def request_stop(db: Session, actor: Actor, body: str = "") -> Decision:
    require(actor, REQUEST_STOP)
    if actor.task.state == "closed":
        raise Conflict("Room is closed")
    existing = db.scalar(
        select(Decision).where(
            Decision.task_id == actor.task.id,
            Decision.kind == "stop_request",
            Decision.active.is_(True),
        )
    )
    if existing:
        return existing
    text = body.strip() or "Pause project work until the current concern is resolved."
    decision = Decision(
        task_id=actor.task.id,
        made_by=actor.id,
        body=text,
        kind="stop_request",
        active=True,
        seq=next_seq(db, actor.task),
    )
    db.add(decision)
    db.flush()
    seq = decision.seq
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="system",
        body=f"Work interruption requested by {actor.participant.name}: {text}",
        seq=seq,
        data={"stop_request_id": decision.id},
    )
    db.add(message)
    append_event(
        db,
        actor.task,
        "stop.requested",
        actor_id=actor.id,
        entity_type="decision",
        entity_id=decision.id,
        payload={"body": text},
        seq=seq,
    )
    db.flush()
    return decision


def resolve_stop(db: Session, actor: Actor, decision: Decision) -> Decision:
    require(actor, RESOLVE_STOP)
    if decision.kind != "stop_request" or not decision.active:
        raise Conflict("This stop request is not active")
    decision.active = False
    decision.revoked_by = actor.id
    decision.revoked_at = utcnow()
    decision.version += 1
    append_event(
        db,
        actor.task,
        "stop.resolved",
        actor_id=actor.id,
        entity_type="decision",
        entity_id=decision.id,
        payload={"by": actor.participant.name},
    )
    db.flush()
    return decision


# ------------------------------- room control -----------------------------


def close_room(db: Session, actor: Actor) -> Task:
    require(actor, CLOSE_ROOM)
    if actor.task.state == "closed":
        return actor.task
    actor.task.state = "closed"
    actor.task.closed_at = utcnow()
    actor.task.closed_by = actor.id
    actor.task.version += 1
    for call in db.scalars(
        select(OracleCall).where(
            OracleCall.task_id == actor.task.id, OracleCall.status == "pending"
        )
    ).all():
        call.status = "failed"
        call.error = "Room was closed while the consultation was pending."
        call.completed_at = utcnow()
    append_event(
        db,
        actor.task,
        "room.closed",
        actor_id=actor.id,
        entity_type="task",
        entity_id=actor.task.id,
        payload={"by": actor.participant.name},
    )
    db.flush()
    return actor.task


def reopen_room(db: Session, actor: Actor) -> Task:
    require(actor, REOPEN_ROOM)
    if actor.task.state != "closed":
        raise Conflict("Room is not closed")
    actor.task.state = "open"
    actor.task.closed_at = None
    actor.task.closed_by = None
    actor.task.version += 1
    append_event(
        db,
        actor.task,
        "room.reopened",
        actor_id=actor.id,
        entity_type="task",
        entity_id=actor.task.id,
        payload={"by": actor.participant.name},
    )
    db.flush()
    return actor.task


def pause_room(db: Session, actor: Actor) -> Task:
    require(actor, PAUSE_ROOM)
    if actor.task.state == "waiting_for_oracle":
        raise Conflict("Room is waiting for the oracle", code="waiting_for_oracle")
    if actor.task.state != "open":
        raise Conflict("Only an open room can be paused")
    actor.task.state = "paused"
    actor.task.version += 1
    append_event(
        db, actor.task, "room.paused", actor_id=actor.id, entity_type="task", entity_id=actor.task.id
    )
    db.flush()
    return actor.task


def resume_room(db: Session, actor: Actor) -> Task:
    require(actor, RESUME_ROOM)
    if actor.task.state == "waiting_for_oracle":
        raise Conflict("The oracle must answer before work can resume", code="waiting_for_oracle")
    if actor.task.state != "paused":
        raise Conflict("Room is not paused")
    actor.task.state = "open"
    actor.task.version += 1
    append_event(
        db, actor.task, "room.resumed", actor_id=actor.id, entity_type="task", entity_id=actor.task.id
    )
    db.flush()
    return actor.task


def set_working_pr(
    db: Session, actor: Actor, *, url: str, number: int | None = None
) -> Task:
    require(actor, SET_WORKING_PR)
    url = url.strip()
    if not url:
        raise ValidationProblem("Pull request URL is required")
    if number is None:
        match = re.search(r"/pull/(\d+)", url)
        number = int(match.group(1)) if match else None
    actor.task.working_pr_url = url
    actor.task.working_pr_number = number
    actor.task.version += 1
    append_event(
        db,
        actor.task,
        "project.working_pr",
        actor_id=actor.id,
        entity_type="task",
        entity_id=actor.task.id,
        payload={"url": url, "number": number},
    )
    db.flush()
    return actor.task


def update_settings(
    db: Session, actor: Actor, *, values: dict[str, Any]
) -> Task:
    require(actor, SETTINGS)
    task = actor.task
    if "repo_url" in values and values["repo_url"] is not None:
        repo_url = str(values["repo_url"]).strip() or None
        if repo_url and repo_url != task.repo_url:
            duplicate = db.scalar(
                select(Task.id).where(Task.repo_url == repo_url, Task.id != task.id)
            )
            if duplicate:
                raise Conflict("This repository already has a room", code="repository_already_has_room")
        task.repo_url = repo_url
    if values.get("repo_path") is not None:
        raw = str(values["repo_path"]).strip()
        if raw and not Path(raw).expanduser().exists():
            raise ValidationProblem("The local repository path does not exist")
        task.repo_path = str(Path(raw).expanduser().resolve()) if raw else None
    if values.get("title"):
        task.title = str(values["title"]).strip()
    if values.get("description") is not None:
        task.description = str(values["description"])
    if values.get("communication_language"):
        task.communication_language = str(values["communication_language"])[:16]
    if values.get("oracle_budget_usd") is not None:
        task.oracle_budget_usd = float(values["oracle_budget_usd"])
    task.version += 1
    append_event(
        db,
        task,
        "room.settings_updated",
        actor_id=actor.id,
        entity_type="task",
        entity_id=task.id,
        payload={"fields": sorted(values.keys())},
    )
    db.flush()
    return task


# ------------------------------- agent configs ----------------------------


def get_agent_config(db: Session, task_id: str, role: str) -> AgentConfig | None:
    return db.scalar(
        select(AgentConfig).where(AgentConfig.task_id == task_id, AgentConfig.role == role)
    )


def config_ready(config: AgentConfig) -> bool:
    return bool(config.enabled and config.model.strip() and config.base_url.strip())


def update_agent_config(
    db: Session,
    settings: Settings,
    actor: Actor,
    config: AgentConfig,
    values: dict[str, Any],
    expected_version: int | None = None,
) -> AgentConfig:
    require(actor, CONFIGURE_AGENTS)
    profile = None
    if values.get("profile_id"):
        profile = settings.profile(values["profile_id"])
        if profile is None:
            raise ValidationProblem("Unknown model profile")
    if expected_version is not None and config.version != expected_version:
        raise Conflict("Agent configuration changed; refresh", code="stale_version")
    config.profile_id = values.get("profile_id", config.profile_id)
    if profile:
        config.provider = profile.provider
        config.model = profile.model
        config.base_url = profile.base_url
        config.api_key_env = profile.api_key_env
    for field in ("model", "base_url", "api_key_env", "temperature", "prompt", "enabled"):
        if field in values and values[field] is not None:
            setattr(config, field, values[field])
    if "runtime_paused" in values and values["runtime_paused"] is not None:
        config.runtime_paused = values["runtime_paused"]
    if "runtime_interval_seconds" in values:
        config.runtime_interval_seconds = values["runtime_interval_seconds"]
    config.version += 1
    config.updated_at = utcnow()
    append_event(
        db,
        actor.task,
        "agent.configured",
        actor_id=actor.id,
        entity_type="agent_config",
        entity_id=config.id,
        payload={"role": config.role, "model": config.model},
    )
    db.flush()
    return config


def list_agent_configs(db: Session, task_id: str) -> list[AgentConfig]:
    return list(
        db.scalars(
            select(AgentConfig).where(AgentConfig.task_id == task_id).order_by(AgentConfig.id)
        ).all()
    )


# ------------------------------- releases ---------------------------------


def publish_release(
    db: Session,
    settings: Settings,
    actor: Actor,
    *,
    summary: str,
    pr_url: str | None = None,
) -> tuple[Release, Message]:
    # Never commit or discard a caller's transaction, including already-flushed
    # writes that are no longer visible in Session.dirty/new/deleted.
    if db.in_transaction():
        raise Conflict("Release requires a session without an active transaction", code="release_transaction_active")
    require(actor, PUBLISH_RELEASE)
    if actor.task.state != "open":
        raise Conflict("Releases require an open room", code="room_not_open")
    summary = summary.strip()
    if not summary:
        raise ValidationProblem("Release summary is required")
    # Snapshot Git configuration before ending the read transaction. Git can take
    # minutes and must not hold a database transaction or lock while it runs.
    from types import SimpleNamespace

    task = actor.task
    git_task = SimpleNamespace(
        id=task.id, workspace_path=task.workspace_path, repo_path=task.repo_path,
        repo_url=task.repo_url, current_tag=task.current_tag,
    )
    db.commit()
    git_release = publish(git_task, settings, summary=summary, pr_url=pr_url)
    db.refresh(task)
    db.refresh(actor.participant)
    require(actor, PUBLISH_RELEASE)
    if task.state != "open" or task.current_tag != git_task.current_tag:
        raise Conflict("Room changed during publication; reconcile the remote tag", code="release_reconcile_required")
    task.current_tag = git_release.version
    task.version += 1
    release = Release(
        task_id=task.id,
        version=git_release.version,
        tag=git_release.tag,
        commit_sha=git_release.commit_sha,
        summary=summary,
        pr_url=pr_url or task.working_pr_url,
        published_by=actor.id,
    )
    db.add(release)
    db.flush()
    seq = next_seq(db, task)
    body = (
        f"Release {release.version} published. Commit {release.commit_sha[:10]}. {summary}"
        + ("" if git_release.pushed else " (Local release; origin push was not available.)")
    )
    message = Message(
        task_id=task.id,
        participant_id=actor.id,
        kind="release",
        body=body,
        seq=seq,
        data={
            "release_id": release.id,
            "version": release.version,
            "tag": release.tag,
            "commit_sha": release.commit_sha,
            "pr_url": release.pr_url,
            "pushed": git_release.pushed,
        },
    )
    db.add(message)
    append_event(
        db,
        task,
        "release.published",
        actor_id=actor.id,
        entity_type="release",
        entity_id=release.id,
        payload={
            "version": release.version,
            "tag": release.tag,
            "commit_sha": release.commit_sha,
            "summary": summary[:500],
        },
        seq=seq,
    )
    db.flush()
    return release, message


# ------------------------------- oracle -----------------------------------


def oracle_config(db: Session, task_id: str) -> AgentConfig | None:
    return get_agent_config(db, task_id, "oracle")


def create_oracle_call(
    db: Session,
    settings: Settings,
    actor: Actor,
    *,
    question: str,
    mode: str,
) -> tuple[OracleCall, str]:
    if not question or not question.strip():
        raise ValidationProblem("Oracle question must not be blank")
    if mode not in {"ordinary", "stop"}:
        raise ValidationProblem("Invalid oracle mode")
    if mode == "stop":
        require(actor, STOP_AND_ASK_ORACLE)
        if actor.task.state in {"closed", "waiting_for_oracle"}:
            raise Conflict("Room cannot start another Stop & Ask Oracle", code="oracle_busy")
        if actor.task.state not in {"open", "paused"}:
            raise Conflict("Room is not available for consultation")
        pending = db.scalar(
            select(OracleCall).where(
                OracleCall.task_id == actor.task.id,
                OracleCall.mode == "stop",
                OracleCall.status.in_(("pending", "running")),
            )
        )
        if pending:
            raise Conflict("An oracle consultation is already running", code="oracle_busy")
    else:
        meta = db.scalar(select(Participant).where(
            Participant.task_id == actor.task.id, Participant.role == "meta"
        ))
        # Only an explicit absence permits ordinary agents to consult the oracle.
        require(actor, CONSULT_ORACLE, meta_present=False if meta and meta.presence == "absent" else True)
        if actor.task.state in {"closed", "waiting_for_oracle"}:
            raise Conflict("Room is not available for ordinary oracle consultation")
    config = oracle_config(db, actor.task.id)
    if config is None or not config_ready(config):
        raise Conflict(
            "The oracle model is not configured. Configure it in Settings.", code="oracle_unconfigured"
        )
    decisions = list(
        db.scalars(
            select(Decision).where(
                Decision.task_id == actor.task.id,
                Decision.active.is_(True),
                Decision.kind != "stop_request",
            )
        ).all()
    )
    questions = list(
        db.scalars(
            select(Question).where(
                Question.task_id == actor.task.id, Question.status == "open"
            )
        ).all()
    )
    disputes = list(
        db.scalars(
            select(Dispute).where(
                Dispute.task_id == actor.task.id, Dispute.status.in_(("open", "escalated"))
            )
        ).all()
    )
    messages = list(
        db.scalars(
            select(Message)
            .where(Message.task_id == actor.task.id)
            .order_by(Message.id.desc())
            .limit(30)
        ).all()
    )[::-1]
    people = participants_map(db, actor.task.id)
    context = select_context(
        task=actor.task,
        question=question,
        decisions=decisions,
        questions=questions,
        disputes=disputes,
        messages=messages,
        participants=people,
        settings=settings,
    )
    profile = settings.profile(config.profile_id)
    input_cost = profile.input_cost_per_mtok if profile else 0.0
    output_cost = profile.output_cost_per_mtok if profile else 0.0
    estimated_cost = (context.estimated_tokens / 1_000_000) * input_cost + (
        800 / 1_000_000
    ) * output_cost
    # Serialize reservations for this room across all callers and processes. A write
    # locks SQLite's writer and the task row on PostgreSQL until caller commit.
    db.execute(update(Task).where(Task.id == actor.task.id).values(id=Task.id))
    state = db.scalar(select(Task.state).where(Task.id == actor.task.id))
    if state in {"closed", "waiting_for_oracle"}:
        raise Conflict("Room is not available for oracle consultation", code="oracle_busy")
    if not actor.is_human:
        cutoff = utcnow() - timedelta(hours=24)
        used = db.scalar(select(func.count(OracleCall.id)).where(
            OracleCall.task_id == actor.task.id,
            ~select(Participant.id).where(
                Participant.id == OracleCall.requested_by, Participant.type == "human"
            ).exists(),
            OracleCall.quota_released.is_(False),
            (((OracleCall.status.in_(("pending", "running"))) & OracleCall.quota_at.is_(None)) |
             (func.coalesce(OracleCall.quota_at, OracleCall.created_at) > cutoff)),
        )) or 0
        if used:
            raise Conflict("The oracle rolling 24-hour quota has been reached", code="oracle_quota_exhausted")
    prior_room_state = state if mode == "stop" else None
    if mode == "stop":
        actor.task.state = "waiting_for_oracle"
        actor.task.version += 1
    call = OracleCall(
        prior_room_state=prior_room_state,
        task_id=actor.task.id,
        requested_by=actor.id,
        mode=mode,
        question=question.strip(),
        context_text=context.text,
        files=context.files,
        file_count=len(context.files),
        estimated_tokens=context.estimated_tokens,
        estimated_cost_usd=round(estimated_cost, 6),
        status="pending",
        provider=config.provider,
        model=config.model,
        seq=next_seq(db, actor.task),
    )
    db.add(call)
    db.flush()
    seq = call.seq
    body = (
        "Stop & Ask Oracle: project work is suspended while the oracle considers the problem."
        if mode == "stop"
        else f"Oracle consultation requested by {actor.participant.name}."
    )
    message = Message(
        task_id=actor.task.id,
        participant_id=actor.id,
        kind="oracle",
        body=body,
        seq=seq,
        data={
            "oracle_call_id": call.id,
            "mode": mode,
            "status": "pending",
            "file_count": call.file_count,
            "estimated_tokens": call.estimated_tokens,
            "estimated_cost_usd": call.estimated_cost_usd,
        },
    )
    db.add(message)
    append_event(
        db,
        actor.task,
        "oracle.requested",
        actor_id=actor.id,
        entity_type="oracle_call",
        entity_id=call.id,
        payload={
            "mode": mode,
            "file_count": call.file_count,
            "estimated_tokens": call.estimated_tokens,
            "question": call.question[:500],
        },
        seq=seq,
    )
    db.flush()
    return call, context.description


def _record_oracle_message(
    db: Session, task: Task, call: OracleCall, body: str, kind: str = "oracle"
) -> Message:
    seq = next_seq(db, task)
    message = Message(
        task_id=task.id,
        participant_id=None,
        kind=kind,
        body=body,
        seq=seq,
        data={
            "oracle_call_id": call.id,
            "mode": call.mode,
            "status": call.status,
            "cost_usd": call.cost_usd,
            "input_tokens": call.input_tokens,
            "output_tokens": call.output_tokens,
        },
    )
    db.add(message)
    append_event(
        db,
        task,
        f"oracle.{call.status}",
        entity_type="oracle_call",
        entity_id=call.id,
        payload={"mode": call.mode, "status": call.status, "cost_usd": call.cost_usd},
        seq=seq,
    )
    return message


def complete_oracle_call(
    db: Session,
    call_id: int,
    *,
    answer: str,
    input_tokens: int | None,
    output_tokens: int | None,
    cost_usd: float,
) -> OracleCall:
    call = db.get(OracleCall, call_id)
    if call is None:
        raise NotFound("Oracle call not found")
    if call.status not in {"pending", "running"}:
        return call
    task = get_task(db, call.task_id)
    call.status = "succeeded"
    call.answer = answer.strip()
    call.input_tokens = input_tokens
    call.output_tokens = output_tokens
    call.cost_usd = round(float(cost_usd or 0.0), 6)
    call.completed_at = utcnow()
    task.oracle_spent_usd = round(task.oracle_spent_usd + call.cost_usd, 6)
    if call.mode == "stop" and task.state == "waiting_for_oracle":
        controlling = db.scalar(
            select(Decision).where(
                Decision.task_id == task.id,
                Decision.kind == "human",
                Decision.active.is_(True),
                Decision.created_at >= call.created_at,
            )
        )
        if controlling or call.prior_room_state == "paused":
            task.state = "paused"
        else:
            task.state = "open"
        task.version += 1
    _record_oracle_message(
        db,
        task,
        call,
        "ORACLE ANSWER\n\n" + (call.answer or "") + "\n\nAgents: refresh the bazaar and consider this answer before continuing.",
    )
    db.flush()
    return call


def fail_oracle_call(
    db: Session, call_id: int, error: str, *, before_submission: bool = False
) -> OracleCall:
    call = db.get(OracleCall, call_id)
    if call is None:
        raise NotFound("Oracle call not found")
    if call.status not in {"pending", "running"}:
        return call
    call.status = "failed"
    requester = db.get(Participant, call.requested_by) if call.requested_by else None
    if before_submission and (requester is None or requester.type != "human"):
        call.quota_released = True
    call.error = error[:4000]
    call.completed_at = utcnow()
    task = get_task(db, call.task_id)
    if call.mode == "stop":
        # Deliberately remain waiting_for_oracle until the human decides how to proceed.
        task.version += 1
    _record_oracle_message(
        db,
        task,
        call,
        f"Oracle consultation failed: {call.error}\nThe room requires a human decision.",
        kind="system",
    )
    db.flush()
    return call


def resume_after_failed_oracle(db: Session, actor: Actor, call: OracleCall) -> Task:
    require(actor, RESOLVE_ORACLE)
    if call.status != "failed":
        raise Conflict("Only a failed consultation can be resolved")
    if call.mode == "stop" and actor.task.state == "waiting_for_oracle":
        actor.task.state = "paused" if call.prior_room_state == "paused" else "open"
        actor.task.version += 1
        seq = next_seq(db, actor.task)
        db.add(
            Message(
                task_id=actor.task.id,
                participant_id=actor.id,
                kind="system",
                body=f"The human resumed work after a failed oracle consultation. {call.error or ''}".strip(),
                seq=seq,
                data={"oracle_call_id": call.id},
            )
        )
        append_event(
            db,
            actor.task,
            "oracle.resumed",
            actor_id=actor.id,
            entity_type="oracle_call",
            entity_id=call.id,
            payload={"note": "human resumed work"},
            seq=seq,
        )
    db.flush()
    return actor.task


# ------------------------------- snapshots --------------------------------


def list_events(db: Session, task_id: str, after: int, limit: int = 100) -> list[dict[str, Any]]:
    events = db.scalars(
        select(Event)
        .where(Event.task_id == task_id, Event.seq > after)
        .order_by(Event.seq)
        .limit(min(limit, 500))
    ).all()
    return [event_dict(event) for event in events]


def read_noise(
    db: Session, task_id: str, *, limit: int, before_id: int | None = None
) -> list[Message]:
    """Return the most recent room messages in chronological order."""
    query = select(Message).where(Message.task_id == task_id)
    if before_id is not None:
        query = query.where(Message.id < before_id)
    return list(reversed(list(db.scalars(query.order_by(Message.id.desc()).limit(limit)).all())))


def build_snapshot(
    db: Session,
    task: Task,
    *,
    history: int = 30,
    runtimes: dict[str, dict[str, Any]] | None = None,
    settings: Settings | None = None,
    include_management: bool = True,
) -> dict[str, Any]:
    from .work_items import projection

    people = participants_map(db, task.id)
    work_sections = projection(db, task.id)
    participants = sorted(people.values(), key=lambda p: (ROLE_ORDER.get(p.role, 99), p.id))
    open_questions = list(
        db.scalars(
            select(Question)
            .where(Question.task_id == task.id, Question.status == "open")
            .order_by(Question.id)
        ).all()
    )
    human_attention = sorted(
        [
            q
            for q in open_questions
            if q.target_type == "human" and q.delegated_by is None
        ],
        key=lambda q: (not q.blocking, q.id),
    )
    question_history = list(
        db.scalars(
            select(Question)
            .where(Question.task_id == task.id, Question.status.in_(("answered", "withdrawn")))
            .order_by(Question.id.desc())
            .limit(50)
        ).all()
    )
    open_disputes = list(
        db.scalars(
            select(Dispute)
            .where(Dispute.task_id == task.id, Dispute.status.in_(("open", "escalated")))
            .order_by(Dispute.id)
        ).all()
    )
    active_decisions = list(
        db.scalars(
            select(Decision)
            .where(
                Decision.task_id == task.id,
                Decision.active.is_(True),
                Decision.kind != "stop_request",
            )
            .order_by(Decision.id.desc())
        ).all()
    )
    stop_requests = list(
        db.scalars(
            select(Decision)
            .where(
                Decision.task_id == task.id,
                Decision.active.is_(True),
                Decision.kind == "stop_request",
            )
            .order_by(Decision.id.desc())
        ).all()
    )
    ideas = list(
        db.scalars(
            select(Idea)
            .where(Idea.task_id == task.id)
            .order_by(Idea.status != "open", Idea.priority.desc(), Idea.id.desc())
            .limit(40)
        ).all()
    )
    noise = read_noise(db, task.id, limit=history)
    releases = list(
        db.scalars(
            select(Release)
            .where(Release.task_id == task.id)
            .order_by(Release.id.desc())
            .limit(10)
        ).all()
    )
    latest_call = db.scalar(
        select(OracleCall)
        .where(OracleCall.task_id == task.id)
        .order_by(OracleCall.id.desc())
        .limit(1)
    )
    oracle_config_record = oracle_config(db, task.id)
    now = utcnow()
    quota_call = db.scalar(
        select(OracleCall).where(
            OracleCall.task_id == task.id,
            ~select(Participant.id).where(
                Participant.id == OracleCall.requested_by, Participant.type == "human"
            ).exists(),
            OracleCall.quota_released.is_(False),
            (((OracleCall.status.in_(("pending", "running"))) & OracleCall.quota_at.is_(None)) |
             (func.coalesce(OracleCall.quota_at, OracleCall.created_at) > now - timedelta(hours=24))),
        ).order_by(OracleCall.id.desc()).limit(1)
    )
    quota_reset_at = None
    if quota_call and quota_call.quota_at:
        quota_reset_at = iso(quota_call.quota_at + timedelta(hours=24))
    elif quota_call and quota_call.status not in {"pending", "running"}:
        quota_reset_at = iso(quota_call.created_at + timedelta(hours=24))
    managed = []
    if include_management:
        managed = list(
            db.scalars(
                select(ManagedAgent)
                .join(Participant, Participant.id == ManagedAgent.participant_id)
                .where(ManagedAgent.task_id == task.id, Participant.presence != "kicked")
                .order_by(ManagedAgent.id)
            ).all()
        )
    management = {
        "builtin_runtime": [
            {"role": c.role, "runtime_paused": c.runtime_paused, "version": c.version}
            for c in list_agent_configs(db, task.id) if c.role != "oracle"
        ] if include_management else [],
        "managed_agents": [
            {
                "id": a.id,
                "participant_id": a.participant_id,
                "name": a.name,
                "role": a.role,
                "profile_id": a.profile_id,
                "status": a.status,
                "runtime_paused": a.runtime_paused,
                "version": a.version,
                "error": a.error,
                "pid": a.pid,
                "created_at": iso(a.created_at),
                "updated_at": iso(a.updated_at),
            }
            for a in managed
        ]
    }
    return {
        "task": task_dict(task),
        **work_sections,
        "snapshot_seq": task.latest_seq,
        "project": {
            "current_tag": task.current_tag,
            "working_pr": {
                "number": task.working_pr_number,
                "url": task.working_pr_url,
            },
            "previous_release": release_dict(releases[0]) if releases else None,
        },
        "participants": [
            participant_dict(p, runtimes) for p in participants
        ],
        "ideas": [idea_dict(i, people) for i in ideas],
        "open_questions": [question_dict(q, people) for q in open_questions],
        "human_attention": [question_dict(q, people) for q in human_attention],
        "question_history": [question_dict(q, people) for q in question_history],
        "open_disputes": [dispute_dict(d, people) for d in open_disputes],
        "active_decisions": [decision_dict(d, people) for d in active_decisions],
        "stop_requests": [decision_dict(d, people) for d in stop_requests],
        "oracle": {
            **oracle_dict(
                latest_call,
                task,
                bool(oracle_config_record and config_ready(oracle_config_record)),
            ),
            "quota_available": quota_call is None,
            "quota_reset_at": quota_reset_at,
            "available": quota_call is None,
            "next_available_at": quota_reset_at,
            "quota_pending": bool(quota_call and quota_call.quota_at is None and quota_call.status in {"pending", "running"}),
        },
        "noise": [message_dict(m, people) for m in noise],
        "releases": [release_dict(r) for r in releases],
        "runtimes": runtimes or {},
        "management": management,
    }


def create_managed_participant(
    db: Session, actor: Actor, *, name: str, role: str, capabilities: list[str] | None = None
) -> tuple[Participant, str]:
    require(actor, MANAGE_AGENTS)
    role = _external_display_role(role)
    if actor.task.state == "closed":
        raise Conflict("Room is closed")
    cleaned = re.sub(r"\s+", " ", name.strip())[:120]
    if not cleaned:
        raise ValidationProblem("Agent name is required")
    token, token_hash = _issue_participant_token()
    participant = Participant(
        task_id=actor.task.id,
        name=cleaned,
        role="external",
        display_role=role,
        type="external",
        presence="active",
        token_hash=token_hash,
        capabilities=[str(c)[:80] for c in (capabilities or [])][:20],
        last_seen=datetime.now(UTC),
    )
    db.add(participant)
    db.flush()
    seq = next_seq(db, actor.task)
    db.add(
        Message(
            task_id=actor.task.id,
            participant_id=participant.id,
            kind="agent",
            body=f"{cleaned} launched as {role} from the control room.",
            seq=seq,
            data={"event": "join", "managed": True, "role": participant.role, "display_role": role},
        )
    )
    append_event(
        db,
        actor.task,
        "participant.joined",
        actor_id=participant.id,
        entity_type="participant",
        entity_id=participant.id,
        payload={"name": cleaned, "role": participant.role, "display_role": role, "managed": True},
        seq=seq,
    )
    db.flush()
    return participant, token


def managed_agent_for_participant(
    db: Session, task_id: str, participant_id: int
) -> ManagedAgent | None:
    return db.scalar(
        select(ManagedAgent).where(
            ManagedAgent.task_id == task_id, ManagedAgent.participant_id == participant_id
        )
    )


def available_profiles(settings: Settings) -> list[dict[str, Any]]:
    import os

    return [
        {
            "id": profile.id,
            "label": profile.label,
            "provider": profile.provider,
            "model": profile.model,
            "base_url": profile.base_url,
            "api_key_env": profile.api_key_env,
            "costs": {
                "input_per_mtok": profile.input_cost_per_mtok,
                "output_per_mtok": profile.output_cost_per_mtok,
            },
            "configured": bool(os.environ.get(profile.api_key_env))
            or profile.base_url.startswith(("http://127.0.0.1", "http://localhost")),
        }
        for profile in settings.model_profiles
    ]


def default_prompts(settings: Settings) -> dict[str, str]:
    return {
        role: _read_prompt(settings, role)
        for role in ("meta", "coder", "police", "renegade", "grey_cardinal", "oracle", "external")
    }


def existing_versions_hint(task: Task) -> str | None:
    return task.current_tag


def valid_repo_version(value: str | None) -> bool:
    try:
        return parse_version(value) is not None
    except ValueError:
        return False
