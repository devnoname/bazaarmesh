"""HTTP API and the single-page control room.

The API is a thin transport layer: authentication, request parsing, one service call, and
serialization. All domain rules live in :mod:`bazaar_mesh.services`.
"""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Iterator

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import HTMLResponse, StreamingResponse
from fastapi.routing import APIRouter
from sqlalchemy import select, update
from sqlalchemy.orm import Session
from pydantic import BaseModel, Field

from .auth import bearer_token
from .config import Settings, get_settings
from .db import new_session
from .errors import AppError, Conflict, Forbidden, NotFound, Unauthorized, ValidationProblem
from .events import get_idempotent, save_idempotent
from .models import (
    AgentConfig,
    Decision,
    Dispute,
    Idea,
    ManagedAgent,
    Message,
    OracleCall,
    Participant,
    PoliceImmunity,
    PoliceWarning,
    PrivateMessage,
    Question,
    Release,
    Task,
)
from .permissions import Actor
from .schemas import (
    AgentConfigUpdate,
    AgentLaunch,
    AnswerCreate,
    CreateRoom,
    DecisionCreate,
    DisputeCreate,
    IdeaCreate,
    IdeaUpdate,
    JoinRequest,
    ManagedAgentUpdate,
    MessageCreate,
    OracleAsk,
    OracleFailureAction,
    ParticipantUpdate,
    QuestionCreate,
    QuestionDelegation,
    ReleaseCreate,
    RoomStateUpdate,
    SettingsUpdate,
    StopRequestCreate,
    VerdictCreate,
    WorkingPRUpdate,
    agent_config_dict,
    decision_dict,
    dispute_dict,
    idea_dict,
    message_dict,
    participant_dict,
    question_dict,
    release_dict,
    task_dict,
)
from .services import (
    actor_for,
    answer_question,
    ask,
    available_profiles,
    build_snapshot,
    cancel_idea,
    close_room,
    complete_idea,
    create_managed_participant,
    create_oracle_call,
    create_room,
    delegate_question,
    escalate_dispute,
    get_agent_config,
    get_participant,
    get_task,
    heartbeat,
    issue_verdict,
    join_room,
    leave_room,
    list_agent_configs,
    list_events,
    make_decision,
    managed_agent_for_participant,
    open_dispute,
    open_human_session,
    participants_map,
    pause_room,
    propose_idea,
    publish_release,
    request_stop,
    reopen_room,
    resolve_stop,
    restore_idea,
    resume_after_failed_oracle,
    resume_room,
    revoke_decision,
    revoke_session,
    say,
    set_presence,
    set_working_pr,
    boost_idea,
    update_agent_config,
    update_settings,
    withdraw_question,
)
from .services import default_prompts
from .work_items import WorkItemCreate, WorkItemPatch, create_item, item_dict, list_items, patch_item

logger = logging.getLogger("bazaar.api")

router = APIRouter(prefix="/api")


# ------------------------------- dependencies -----------------------------


def get_db() -> Iterator[Session]:
    db = new_session()
    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _settings_dep() -> Settings:
    return get_settings()


def _session_cookie(settings: Settings) -> str:
    return settings.session_cookie


def _room_cookie(settings: Settings, task_id: str) -> str:
    # Cookie names cannot safely contain arbitrary room identifiers.
    import hashlib

    return f"{settings.session_cookie}_{hashlib.sha256(task_id.encode()).hexdigest()}"


def _room_session_token(request: Request, settings: Settings, task_id: str) -> str | None:
    return request.cookies.get(_room_cookie(settings, task_id)) or request.cookies.get(_session_cookie(settings))


def resolve_actor(db: Session, request: Request, task_id: str, *, track_presence: bool = True) -> Actor:
    settings = get_settings()
    task = get_task(db, task_id)
    token = bearer_token(request.headers.get("authorization"))
    if token:
        from .auth import hash_secret

        participant = db.scalar(
            select(Participant).where(
                Participant.task_id == task.id,
                Participant.token_hash == hash_secret(token),
            )
        )
        if participant is not None:
            if participant.presence != "active":
                raise Forbidden(
                    f"Participant presence is {participant.presence}",
                    code="not_a_participant",
                )
            return Actor(participant=participant, task=task)
    cookie = _room_session_token(request, settings, task_id)
    if cookie:
        from .services import session_by_token

        session = session_by_token(db, cookie)
        if session is not None and session.task_id == task.id:
            participant = db.get(Participant, session.participant_id)
            if participant is None:
                raise Unauthorized("Session participant no longer exists")
            if not track_presence and participant.presence != "active":
                raise Forbidden(
                    f"Participant presence is {participant.presence}",
                    code="not_a_participant",
                )
            if track_presence:
                now = datetime.now(UTC)
                session.last_seen = now
                participant.last_seen = now
                if participant.presence != "active":
                    participant.presence = "active"
                    participant.version += 1
            return Actor(participant=participant, task=task)
    raise Unauthorized("Sign in to the room first", code="unauthenticated")


def current_actor(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> Actor:
    return resolve_actor(db, request, task_id)


# ------------------------------- police -----------------------------------

class PoliceWarningCreate(BaseModel):
    reason: str = Field(min_length=1, max_length=20000)


class PoliceEviction(BaseModel):
    warning_id: int | None = None
    expected_version: int | None = None


class PoliceImmunityUpdate(BaseModel):
    enabled: bool


class PoliceRestore(BaseModel):
    expected_version: int | None = None


def _police_warning_dict(warning: Any) -> dict[str, Any]:
    return {key: (value.isoformat() if isinstance(value, datetime) else value) for key in (
        'id', 'task_id', 'participant_id', 'issued_by', 'reason', 'created_at',
        'evicted_at', 'restored_at', 'resolved_at', 'resolved_by'
    ) for value in [getattr(warning, key)]}


@router.get('/rooms/{task_id}/police')
def police_status(task_id: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id, track_presence=False)
    if actor.type != 'human' or actor.role != 'human':
        raise Forbidden('action requires the human')
    warnings = db.scalars(select(PoliceWarning).where(PoliceWarning.task_id == task_id).order_by(PoliceWarning.id.desc())).all()
    immunities = db.scalars(select(PoliceImmunity.participant_id).where(PoliceImmunity.task_id == task_id, PoliceImmunity.revoked_at.is_(None))).all()
    return {'warnings': [_police_warning_dict(w) for w in warnings], 'protected_participant_ids': list(immunities)}


@router.post('/rooms/{task_id}/police/participants/{participant_id}/warnings')
def police_warn(task_id: str, participant_id: int, data: PoliceWarningCreate, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .police import warn
    actor = resolve_actor(db, request, task_id, track_presence=False)
    return {'warning': _police_warning_dict(warn(db, task_id, actor.id, participant_id, data.reason))}


@router.post('/rooms/{task_id}/police/warnings/{warning_id}/resolve')
def police_resolve(task_id: str, warning_id: int, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .police import resolve
    actor = resolve_actor(db, request, task_id, track_presence=False)
    return {'warning': _police_warning_dict(resolve(db, task_id, actor.id, warning_id))}


@router.put('/rooms/{task_id}/police/participants/{participant_id}/immunity')
def police_immunity(task_id: str, participant_id: int, data: PoliceImmunityUpdate, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .police import set_immunity
    actor = resolve_actor(db, request, task_id, track_presence=False)
    set_immunity(db, task_id, actor.id, participant_id, data.enabled)
    return {'enabled': data.enabled}


@router.post('/rooms/{task_id}/police/participants/{participant_id}/evict')
async def police_evict(task_id: str, participant_id: int, data: PoliceEviction, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .police import evict
    from .agents_bridge import stop_managed
    actor = resolve_actor(db, request, task_id, track_presence=False)
    participant = evict(db, task_id, actor.id, participant_id, warning_id=data.warning_id, expected_version=data.expected_version)
    managed_ids = list(db.scalars(select(ManagedAgent.id).where(ManagedAgent.task_id == task_id, ManagedAgent.participant_id == participant_id)))
    result = {'participant': participant_dict(participant)}
    db.commit()
    for managed_id in managed_ids:
        await stop_managed(managed_id)
    return result


@router.post('/rooms/{task_id}/police/participants/{participant_id}/restore')
def police_restore(task_id: str, participant_id: int, data: PoliceRestore, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .police import restore
    actor = resolve_actor(db, request, task_id, track_presence=False)
    participant, token = restore(db, task_id, actor.id, participant_id, expected_version=data.expected_version)
    return {'participant': participant_dict(participant), 'token': token}


class PrivateMessageCreate(BaseModel):
    body: str = Field(min_length=1, max_length=20000)
    expected_latest_id: int | None = Field(default=None, gt=0)


def _private_conversation(db: Session, actor: Actor, participant_id: int) -> Participant:
    participant = db.get(Participant, participant_id)
    if participant is None or participant.task_id != actor.task.id or participant.type == "human":
        raise NotFound("Conversation not found")
    if not (actor.type == "human" and actor.role == "human") and actor.id != participant.id:
        raise NotFound("Conversation not found")
    return participant


def _private_message_dict(message: PrivateMessage) -> dict[str, Any]:
    return {"id": message.id, "participant_id": message.participant_id,
            "sender_id": message.sender_id, "body": message.body,
            "created_at": message.created_at.isoformat()}


@router.get("/rooms/{task_id}/private-conversations/{participant_id}/messages")
def read_private_messages(task_id: str, participant_id: int, request: Request, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    actor = resolve_actor(db, request, task_id, track_presence=False)
    _private_conversation(db, actor, participant_id)
    messages = db.scalars(select(PrivateMessage).where(
        PrivateMessage.task_id == task_id, PrivateMessage.participant_id == participant_id
    ).order_by(PrivateMessage.id)).all()
    return {"messages": [_private_message_dict(message) for message in messages]}


@router.post("/rooms/{task_id}/private-conversations/{participant_id}/messages")
def send_private_message(task_id: str, participant_id: int, payload: PrivateMessageCreate,
                         request: Request, response: Response, db: Session = Depends(get_db)):
    response.headers["Cache-Control"] = "no-store"
    actor = resolve_actor(db, request, task_id, track_presence=False)
    _private_conversation(db, actor, participant_id)
    body = payload.body.strip()
    if not body:
        raise ValidationProblem("Message must not be blank")
    # Serialize all conversation writes before reading the latest turn. This row
    # lock is held until the request transaction commits (also on SQLite).
    db.execute(update(Task).where(Task.id == task_id).values(id=Task.id))
    if actor.id == participant_id:
        if payload.expected_latest_id is None:
            raise ValidationProblem("Agent replies require expected_latest_id")
        latest = db.scalar(select(PrivateMessage).where(
            PrivateMessage.task_id == task_id, PrivateMessage.participant_id == participant_id
        ).order_by(PrivateMessage.id.desc()).limit(1))
        if latest is None or latest.id != payload.expected_latest_id or latest.sender_id == participant_id:
            raise Conflict("Private conversation changed", code="stale_private_message")
    elif payload.expected_latest_id is not None:
        raise ValidationProblem("Only agent replies may specify expected_latest_id")
    message = PrivateMessage(task_id=task_id, participant_id=participant_id, sender_id=actor.id, body=body)
    db.add(message)
    db.flush()
    return _private_message_dict(message)


def _idem_header(idempotency_key: str | None) -> str | None:
    return (idempotency_key or "").strip() or None


def mutate(
    db: Session,
    actor: Actor,
    endpoint: str,
    key: str | None,
    payload: dict[str, Any],
    action: Any,
) -> dict[str, Any]:
    key = (key or "").strip() or None
    if key:
        if endpoint in {"oracle_stop", "oracle_ordinary"}:
            db.execute(update(Task).where(Task.id == actor.task.id).values(id=Task.id))
        cached = get_idempotent(db, actor.task.id, key, actor.id, endpoint, payload)
        if cached is not None:
            return cached
    result = action()
    if key:
        save_idempotent(db, actor.task.id, key, actor.id, endpoint, payload, result)
    return result


# ------------------------------- bootstrap --------------------------------


@router.post("/rooms", status_code=201)
def create_room_endpoint(
    data: CreateRoom, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    settings = get_settings()
    task, owner_key, task_key = create_room(db, settings, data)
    base = settings.public_url.rstrip("/")
    return {
        "task": task_dict(task),
        "owner_key": owner_key,
        "task_key": task_key,
        "login_url": f"{base}/?room={task.id}",
        "task_url": f"{base}/?room={task.id}",
    }


@router.post("/rooms/{task_id}/login")
def login_endpoint(
    task_id: str, body: dict[str, Any], request: Request, response: Response,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    task = get_task(db, task_id)
    owner_key = str(body.get("owner_key") or "")
    human, token = open_human_session(db, task, owner_key)
    settings = get_settings()
    response.set_cookie(
        _room_cookie(settings, task_id),
        token,
        max_age=60 * 60 * 24 * 30,
        httponly=True,
        samesite="lax",
        secure=settings.session_secure,
        path="/",
    )
    return {
        "task": task_dict(task),
        "participant": participant_dict(human),
    }


@router.post("/rooms/{task_id}/logout")
def logout_endpoint(
    task_id: str, request: Request, response: Response, db: Session = Depends(get_db)
) -> dict[str, Any]:
    settings = get_settings()
    cookie = _room_session_token(request, settings, task_id)
    if cookie:
        from .services import session_by_token

        session = session_by_token(db, cookie)
        if session is not None and session.task_id == task_id:
            revoke_session(db, cookie)
    response.delete_cookie(_room_cookie(settings, task_id), path="/")
    response.delete_cookie(settings.session_cookie, path="/")
    return {"ok": True}


@router.get("/rooms/{task_id}/session")
def session_endpoint(actor: Actor = Depends(current_actor)) -> dict[str, Any]:
    return {"task": task_dict(actor.task), "participant": participant_dict(actor.participant)}


@router.get("/rooms/{task_id}/messages")
def messages_read_endpoint(task_id: str, request: Request, limit: int = 30, before_id: int | None = None, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .entity_reads import read_messages

    actor = resolve_actor(db, request, task_id, track_presence=False)
    return read_messages(db, actor.task, limit, before_id)


@router.get("/rooms/{task_id}/{kind}/{entity_id:int}")
def entity_read_endpoint(task_id: str, entity_id: int, kind: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .entity_reads import read_entity

    actor = resolve_actor(db, request, task_id, track_presence=False)
    return read_entity(db, actor.task, kind, entity_id)


@router.get("/rooms/{task_id}/releases")
def releases_read_endpoint(task_id: str, request: Request, limit: int = 100, db: Session = Depends(get_db)) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id, track_presence=False)
    rows = list(
        db.scalars(
            select(Release)
            .where(Release.task_id == actor.task.id)
            .order_by(Release.id.desc())
            .limit(max(1, min(limit, 100)))
        ).all()
    )
    return {"releases": [release_dict(r) for r in rows]}


@router.get("/rooms/{task_id}/oracle")
def oracle_read_endpoint(task_id: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    from .services import config_ready, oracle_config as get_oracle_config

    actor = resolve_actor(db, request, task_id, track_presence=False)
    call = db.scalar(
        select(OracleCall)
        .where(OracleCall.task_id == actor.task.id)
        .order_by(OracleCall.id.desc())
        .limit(1)
    )
    task = actor.task
    oracle_cfg = get_oracle_config(db, task.id)
    configured = bool(oracle_cfg and config_ready(oracle_cfg))
    latest = None
    if call is not None:
        latest = {
            "id": call.id,
            "mode": call.mode,
            "question": call.question,
            "status": call.status,
            "answer": call.answer,
            "created_at": call.created_at.isoformat() if call.created_at else None,
            "completed_at": call.completed_at.isoformat() if call.completed_at else None,
        }
    return {
        "configured": configured,
        "budget_usd": task.oracle_budget_usd,
        "spent_usd": round(task.oracle_spent_usd, 6),
        "remaining_usd": round(max(0.0, task.oracle_budget_usd - task.oracle_spent_usd), 6),
        "latest": latest,
    }


@router.get("/rooms/{task_id}/snapshot")
def snapshot_endpoint(
    task_id: str,
    history: int = 30,
    request: Request = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id, track_presence=False)
    settings = get_settings()
    from .agents_bridge import get_runtime_statuses, running_agent_count

    snapshot = build_snapshot(
        db,
        actor.task,
        history=max(1, min(history, settings.history_max)),
        runtimes=get_runtime_statuses(actor.task.id),
        settings=settings,
        include_management=False,
    )
    snapshot["running_agent_count"] = running_agent_count(db, actor.task.id)
    return snapshot


@router.get("/rooms/{task_id}/bazaar")
def bazaar_endpoint(
    task_id: str,
    history: int = 30,
    request: Request = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from .bazaar import build_bazaar

    actor = resolve_actor(db, request, task_id, track_presence=False)
    return build_bazaar(db, actor.task, max(1, min(history, get_settings().history_max)))


@router.get("/rooms/{task_id}/document")
def room_document_get(task_id: str, request: Request, db: Session = Depends(get_db)) -> dict[str, str]:
    from .room_document import read_document

    resolve_actor(db, request, task_id, track_presence=False)
    db.commit()
    return {"content": read_document(get_settings(), task_id)}


@router.put("/rooms/{task_id}/document")
def room_document_put(task_id: str, body: dict[str, Any], request: Request, db: Session = Depends(get_db)) -> dict[str, str]:
    from .room_document import write_document

    actor = resolve_actor(db, request, task_id, track_presence=False)
    if not actor.is_human:
        raise Forbidden("Only the human may edit the room document")
    content = body.get("content")
    if not isinstance(content, str):
        raise ValidationProblem("content must be a string")
    db.commit()
    write_document(get_settings(), task_id, content)
    return {"content": content}


@router.get("/rooms/{task_id}/activity")
def activity_endpoint(
    task_id: str,
    after: int = 0,
    request: Request = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Read best-effort local activity, independently of durable room events."""
    resolve_actor(db, request, task_id, track_presence=False)
    from .activity import activity

    return activity.read(task_id, max(0, after))


@router.get("/rooms/{task_id}/events")
def events_endpoint(
    task_id: str,
    after: int = 0,
    request: Request = None,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    resolve_actor(db, request, task_id)
    return {"events": list_events(db, task_id, after)}


@router.get("/rooms/{task_id}/stream")
async def stream_endpoint(task_id: str, after: int = 0, request: Request = None) -> StreamingResponse:
    settings = get_settings()
    cookie = _room_session_token(request, settings, task_id) if request else None
    bearer = bearer_token(request.headers.get("authorization")) if request else None

    def authorized() -> bool:
        with new_session() as db:
            try:
                if bearer:
                    from .auth import hash_secret

                    participant = db.scalar(
                        select(Participant).where(
                            Participant.task_id == task_id,
                            Participant.token_hash == hash_secret(bearer),
                        )
                    )
                    return participant is not None
                if cookie:
                    from .services import session_by_token

                    session = session_by_token(db, cookie)
                    return session is not None and session.task_id == task_id
                return False
            except Exception:  # noqa: BLE001
                return False

    if not authorized():
        raise Unauthorized("Sign in to the room first", code="unauthenticated")

    # EventSource reconnects with Last-Event-ID even when the original URL has an
    # after parameter. Prefer the newer cursor so reconnects do not replay events.
    last_event_id = request.headers.get("last-event-id", "") if request else ""
    try:
        cursor = max(0, after, int(last_event_id))
    except ValueError:
        cursor = max(0, after)

    async def generator() -> Any:
        last = cursor
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            with new_session() as db:
                task = db.get(Task, task_id)
                if task is None:
                    return
                rows = list_events(db, task_id, last, limit=200)
            if rows:
                idle = 0
                for row in rows:
                    last = int(row["seq"])
                    yield (
                        f"id: {last}\n"
                        f"event: {row['type']}\n"
                        f"data: {json.dumps(row, ensure_ascii=False)}\n\n"
                    )
            else:
                idle += 1
                if idle % 15 == 0:
                    yield ": keep-alive\n\n"
            await asyncio.sleep(1.0)

    return StreamingResponse(
        generator(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.post("/rooms/{task_id}/join")
def join_endpoint(task_id: str, data: JoinRequest, db: Session = Depends(get_db)) -> dict[str, Any]:
    task = get_task(db, task_id)
    participant, token = join_room(
        db,
        task,
        task_key=data.task_key,
        name=data.name,
        role=data.role,
        capabilities=data.capabilities,
    )
    return {"token": token, "participant": participant_dict(participant), "task_id": task.id}


# ------------------------------- bazaar -----------------------------------


@router.post("/rooms/{task_id}/messages")
def say_endpoint(
    task_id: str,
    data: MessageCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    payload = data.model_dump()
    return mutate(
        db, actor, "say", _idem_header(idempotency_key), payload,
        lambda: _say_result(db, actor, data.body),
    )


def _say_result(db: Session, actor: Actor, body: str) -> dict[str, Any]:
    message = say(db, actor, body)
    people = participants_map(db, actor.task.id)
    return {"entity": message_dict(message, people), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/questions")
def ask_endpoint(
    task_id: str,
    data: QuestionCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    payload = data.model_dump()

    def action() -> dict[str, Any]:
        question = ask(
            db,
            actor,
            body=data.body,
            target_type=data.target_type,
            target_participant_id=data.target_participant_id,
            blocking=data.blocking,
            reason=data.reason,
            suggested_answers=data.suggested_answers,
            source_message_id=data.source_message_id,
        )
        return {
            "entity": question_dict(question, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "ask", _idem_header(idempotency_key), payload, action)


@router.post("/rooms/{task_id}/questions/{question_id}/answer")
def answer_endpoint(
    task_id: str,
    question_id: int,
    data: AnswerCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    question = _question(db, task_id, question_id)
    payload = {"question_id": question_id, **data.model_dump()}

    def action() -> dict[str, Any]:
        updated, message = answer_question(
            db, actor, question, data.body, data.expected_version
        )
        people = participants_map(db, actor.task.id)
        return {
            "entity": question_dict(updated, people),
            "message": message_dict(message, people),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "answer", _idem_header(idempotency_key), payload, action)


@router.post("/rooms/{task_id}/questions/{question_id}/withdraw")
def withdraw_endpoint(
    task_id: str,
    question_id: int,
    request: Request,
    data: QuestionDelegation | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    question = _question(db, task_id, question_id)
    expected = data.expected_version if data else None
    payload = {"question_id": question_id, "expected_version": expected}

    def action() -> dict[str, Any]:
        updated = withdraw_question(db, actor, question, expected)
        return {
            "entity": question_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "withdraw_question", _idem_header(idempotency_key), payload, action)


@router.post("/rooms/{task_id}/questions/{question_id}/delegate")
def delegate_endpoint(
    task_id: str,
    question_id: int,
    request: Request,
    data: QuestionDelegation | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    question = _question(db, task_id, question_id)
    expected = data.expected_version if data else None
    payload = {"question_id": question_id, "expected_version": expected}

    def action() -> dict[str, Any]:
        updated = delegate_question(db, actor, question, expected)
        return {
            "entity": question_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "delegate_question", _idem_header(idempotency_key), payload, action)


def _question(db: Session, task_id: str, question_id: int) -> Question:
    question = db.scalar(
        select(Question).where(Question.id == question_id, Question.task_id == task_id)
    )
    if question is None:
        raise NotFound("Question not found")
    return question


@router.get("/rooms/{task_id}/work-items")
def work_items_list(task_id: str, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    resolve_actor(db, request, task_id, track_presence=False)
    return {"items": [item_dict(item) for item in list_items(db, task_id)]}


@router.post("/rooms/{task_id}/work-items")
def work_items_create(task_id: str, data: WorkItemCreate, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    item = create_item(db, actor, data)
    return {"entity": item_dict(item), "seq": actor.task.latest_seq}


@router.patch("/rooms/{task_id}/work-items/{item_id}")
def work_items_patch(task_id: str, item_id: int, data: WorkItemPatch, request: Request, db: Session = Depends(get_db)) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    item = patch_item(db, actor, item_id, data)
    return {"entity": item_dict(item), "seq": actor.task.latest_seq}


# ------------------------------- ideas ------------------------------------


@router.post("/rooms/{task_id}/ideas")
def idea_create_endpoint(
    task_id: str,
    data: IdeaCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    payload = data.model_dump()

    def action() -> dict[str, Any]:
        idea = propose_idea(db, actor, title=data.title, body=data.body)
        return {
            "entity": idea_dict(idea, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "propose_idea", _idem_header(idempotency_key), payload, action)


def _idea(db: Session, task_id: str, idea_id: int) -> Idea:
    idea = db.scalar(select(Idea).where(Idea.id == idea_id, Idea.task_id == task_id))
    if idea is None:
        raise NotFound("Idea not found")
    return idea


@router.post("/rooms/{task_id}/ideas/{idea_id}/{action_name}")
def idea_action_endpoint(
    task_id: str,
    idea_id: int,
    action_name: str,
    request: Request,
    data: IdeaUpdate | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    idea = _idea(db, task_id, idea_id)
    expected = data.expected_version if data else None
    operations = {
        "boost": boost_idea,
        "cancel": cancel_idea,
        "restore": restore_idea,
        "complete": complete_idea,
    }
    operation = operations.get(action_name)
    if operation is None:
        raise NotFound("Unknown idea action")
    payload = {"idea_id": idea_id, "expected_version": expected}

    def action() -> dict[str, Any]:
        updated = operation(db, actor, idea, expected)
        return {
            "entity": idea_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, f"idea_{action_name}", _idem_header(idempotency_key), payload, action
    )


# ------------------------------- disputes ---------------------------------


@router.post("/rooms/{task_id}/disputes")
def dispute_create_endpoint(
    task_id: str,
    data: DisputeCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    payload = data.model_dump()

    def action() -> dict[str, Any]:
        dispute = open_dispute(db, actor, subject=data.subject, body=data.body)
        return {
            "entity": dispute_dict(dispute, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "open_dispute", _idem_header(idempotency_key), payload, action)


def _dispute(db: Session, task_id: str, dispute_id: int) -> Dispute:
    dispute = db.scalar(
        select(Dispute).where(Dispute.id == dispute_id, Dispute.task_id == task_id)
    )
    if dispute is None:
        raise NotFound("Dispute not found")
    return dispute


@router.post("/rooms/{task_id}/disputes/{dispute_id}/escalate")
def dispute_escalate_endpoint(
    task_id: str,
    dispute_id: int,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    dispute = _dispute(db, task_id, dispute_id)

    def action() -> dict[str, Any]:
        updated = escalate_dispute(db, actor, dispute)
        return {
            "entity": dispute_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, "escalate_dispute", _idem_header(idempotency_key), {"dispute_id": dispute_id}, action
    )


@router.post("/rooms/{task_id}/disputes/{dispute_id}/verdict")
def dispute_verdict_endpoint(
    task_id: str,
    dispute_id: int,
    data: VerdictCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    dispute = _dispute(db, task_id, dispute_id)
    payload = {"dispute_id": dispute_id, **data.model_dump()}

    def action() -> dict[str, Any]:
        updated = issue_verdict(db, actor, dispute, data.verdict, data.expected_version)
        return {
            "entity": dispute_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "issue_verdict", _idem_header(idempotency_key), payload, action)


# ------------------------------- decisions --------------------------------


@router.post("/rooms/{task_id}/decisions")
def decision_create_endpoint(
    task_id: str,
    data: DecisionCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    payload = data.model_dump()

    def action() -> dict[str, Any]:
        decision = make_decision(db, actor, data.body)
        return {
            "entity": decision_dict(decision, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(db, actor, "make_decision", _idem_header(idempotency_key), payload, action)


@router.post("/rooms/{task_id}/decisions/{decision_id}/revoke")
def decision_revoke_endpoint(
    task_id: str,
    decision_id: int,
    request: Request,
    data: IdeaUpdate | None = None,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    decision = db.scalar(
        select(Decision).where(Decision.id == decision_id, Decision.task_id == task_id)
    )
    if decision is None:
        raise NotFound("Decision not found")
    expected = data.expected_version if data else None

    def action() -> dict[str, Any]:
        updated = revoke_decision(db, actor, decision, expected)
        return {
            "entity": decision_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, "revoke_decision", _idem_header(idempotency_key),
        {"decision_id": decision_id, "expected_version": expected}, action,
    )


@router.post("/rooms/{task_id}/stop-requests")
def stop_create_endpoint(
    task_id: str,
    data: StopRequestCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)

    def action() -> dict[str, Any]:
        decision = request_stop(db, actor, data.body)
        return {
            "entity": decision_dict(decision, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, "request_stop", _idem_header(idempotency_key), data.model_dump(), action
    )


@router.post("/rooms/{task_id}/stop-requests/{decision_id}/resolve")
def stop_resolve_endpoint(
    task_id: str,
    decision_id: int,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    decision = db.scalar(
        select(Decision).where(Decision.id == decision_id, Decision.task_id == task_id)
    )
    if decision is None:
        raise NotFound("Stop request not found")

    def action() -> dict[str, Any]:
        updated = resolve_stop(db, actor, decision)
        return {
            "entity": decision_dict(updated, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, "resolve_stop", _idem_header(idempotency_key),
        {"decision_id": decision_id}, action,
    )


# ------------------------------- room control -----------------------------


@router.post("/rooms/{task_id}/pause")
def pause_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    return {"entity": task_dict(pause_room(db, actor)), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/resume")
def resume_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    return {"entity": task_dict(resume_room(db, actor)), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/close")
def close_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    return {"entity": task_dict(close_room(db, actor)), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/reopen")
def reopen_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    return {"entity": task_dict(reopen_room(db, actor)), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/state")
def state_endpoint(
    task_id: str,
    data: RoomStateUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    task = pause_room(db, actor) if data.state == "paused" else resume_room(db, actor)
    return {"entity": task_dict(task), "seq": actor.task.latest_seq}


@router.put("/rooms/{task_id}/settings")
def settings_endpoint(
    task_id: str,
    data: SettingsUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    values = data.model_dump(exclude_unset=True)
    task = update_settings(db, actor, values=values)
    return {"entity": task_dict(task), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/working-pr")
def working_pr_endpoint(
    task_id: str,
    data: WorkingPRUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    task = set_working_pr(db, actor, url=data.url, number=data.number)
    return {"entity": task_dict(task), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/releases")
def release_endpoint(
    task_id: str,
    data: ReleaseCreate,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id, track_presence=False)
    settings = get_settings()

    def action() -> dict[str, Any]:
        # Authentication and idempotency lookup are read-only for this endpoint.
        # End their transaction before the release service starts Git.
        db.rollback()
        release, message = publish_release(
            db, settings, actor, summary=data.summary, pr_url=data.pr_url
        )
        return {
            "entity": release_dict(release),
            "message": message_dict(message, participants_map(db, actor.task.id)),
            "seq": actor.task.latest_seq,
        }

    return mutate(
        db, actor, "publish_release", _idem_header(idempotency_key), data.model_dump(), action
    )


# ------------------------------- presence ---------------------------------


@router.post("/rooms/{task_id}/heartbeat")
def heartbeat_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    heartbeat(db, actor.participant)
    return {"ok": True}


@router.post("/rooms/{task_id}/leave")
def leave_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    participant = leave_room(db, actor)
    return {"entity": participant_dict(participant), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/participants/{participant_id}/presence")
def presence_endpoint(
    task_id: str,
    participant_id: int,
    data: ParticipantUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    target = get_participant(db, task_id, participant_id)
    updated = set_presence(db, actor, target, data.presence, data.expected_version)
    return {"entity": participant_dict(updated), "seq": actor.task.latest_seq}


# ------------------------------- oracle -----------------------------------


@router.post("/rooms/{task_id}/oracle")
def oracle_endpoint(
    task_id: str,
    data: OracleAsk,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    settings = get_settings()
    payload = {"question": data.question, "mode": "stop"}

    created = False

    def action() -> dict[str, Any]:
        nonlocal created
        call, description = create_oracle_call(
            db, settings, actor, question=data.question, mode="stop"
        )
        created = True
        return {
            "entity": _oracle_dict(call),
            "context": description,
            "seq": actor.task.latest_seq,
        }

    result = mutate(db, actor, "oracle_stop", _idem_header(idempotency_key), payload, action)
    call_id = (result.get("entity") or {}).get("id")
    if created and call_id:
        # The worker uses a separate session and must only see committed requests.
        db.commit()
        from .agents_bridge import schedule_oracle

        schedule_oracle(int(call_id))
    return result


@router.post("/rooms/{task_id}/oracle/ordinary")
def oracle_ordinary_endpoint(
    task_id: str,
    data: OracleAsk,
    request: Request,
    idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    settings = get_settings()
    payload = {"question": data.question, "mode": "ordinary"}

    created = False

    def action() -> dict[str, Any]:
        nonlocal created
        call, description = create_oracle_call(
            db, settings, actor, question=data.question, mode="ordinary"
        )
        created = True
        return {
            "entity": _oracle_dict(call),
            "context": description,
            "seq": actor.task.latest_seq,
        }

    result = mutate(
        db, actor, "oracle_ordinary", _idem_header(idempotency_key), payload, action
    )
    call_id = (result.get("entity") or {}).get("id")
    if created and call_id:
        # The worker uses a separate session and must only see committed requests.
        db.commit()
        from .agents_bridge import schedule_oracle

        schedule_oracle(int(call_id))
    return result


@router.post("/rooms/{task_id}/oracle/{call_id}/resolve")
def oracle_resolve_endpoint(
    task_id: str,
    call_id: int,
    data: OracleFailureAction,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    call = db.get(OracleCall, call_id)
    if call is None or call.task_id != task_id:
        raise NotFound("Oracle call not found")
    if data.action == "retry":
        raise Conflict(
            "Failed paid calls are not retried automatically. Start a new consultation instead.",
            code="oracle_retry_requires_new_request",
        )
    task = resume_after_failed_oracle(db, actor, call)
    return {"entity": task_dict(task), "seq": actor.task.latest_seq}


def _oracle_dict(call: OracleCall) -> dict[str, Any]:
    return {
        "id": call.id,
        "mode": call.mode,
        "question": call.question,
        "status": call.status,
        "estimated_tokens": call.estimated_tokens,
        "estimated_cost_usd": call.estimated_cost_usd,
        "file_count": call.file_count,
        "files": call.files or [],
        "created_at": call.created_at.isoformat() if call.created_at else None,
    }


# ------------------------------- agent configuration ----------------------


@router.get("/rooms/{task_id}/agents")
def agents_endpoint(
    task_id: str, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may inspect agent configuration")
    settings = get_settings()
    configs = [agent_config_dict(c) for c in list_agent_configs(db, task_id)]
    return {
        "configs": configs,
        "profiles": available_profiles(settings),
        "prompts": default_prompts(settings),
        "managed": _managed_list(db, task_id),
    }


@router.put("/rooms/{task_id}/agents/{role}")
def agent_config_endpoint(
    task_id: str,
    role: str,
    data: AgentConfigUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if role not in {"meta", "coder", "police", "renegade", "grey_cardinal", "oracle"}:
        raise NotFound("Unknown built-in role")
    config = get_agent_config(db, task_id, role)
    if config is None:
        raise NotFound("Agent configuration not found")
    values = data.model_dump(exclude_unset=True)
    expected = values.pop("expected_version", None)
    updated = update_agent_config(db, get_settings(), actor, config, values, expected)
    return {"entity": agent_config_dict(updated), "seq": actor.task.latest_seq}


@router.post("/rooms/{task_id}/agents/{role}/runtime")
def agent_runtime_endpoint(
    task_id: str,
    role: str,
    body: dict[str, Any],
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may control built-in runtimes")
    if role not in {"meta", "coder", "police", "renegade", "grey_cardinal"}:
        raise NotFound("Only persistent built-in agents have runtimes")
    action = str(body.get("action") or "")
    from .agents_bridge import control_runtime

    result = control_runtime(task_id, role, action)
    return {"runtime": result}


# ------------------------------- managed agents ---------------------------


def _managed_list(db: Session, task_id: str) -> list[dict[str, Any]]:
    rows = list(
        db.scalars(
            select(ManagedAgent).where(ManagedAgent.task_id == task_id).order_by(ManagedAgent.id)
        ).all()
    )
    return [
        {
            "id": row.id,
            "participant_id": row.participant_id,
            "name": row.name,
            "role": row.role,
            "profile_id": row.profile_id,
            "status": row.status,
            "error": row.error,
            "pid": row.pid,
            "runtime_paused": row.runtime_paused,
            "runtime_interval_seconds": row.runtime_interval_seconds,
            "version": row.version,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]


@router.get("/rooms/{task_id}/runtime")
def runtime_state_endpoint(
    task_id: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """Public read-only view of the caller's own runtime controls.

    Managed agents poll this between cycles: ``paused`` suppresses cycles without
    stopping presence, and ``interval_seconds`` replaces the default poll delay
    after a completed cycle. Reads never update presence.
    """
    actor = resolve_actor(db, request, task_id, track_presence=False)
    managed = managed_agent_for_participant(db, task_id, actor.id)
    paused: bool = False
    interval: float | None = None
    if managed is not None:
        paused = bool(managed.runtime_paused)
        interval = managed.runtime_interval_seconds
    else:
        role = actor.role
        if role in {"meta", "coder", "police", "renegade", "grey_cardinal", "oracle"}:
            config = get_agent_config(db, task_id, role)
            if config is not None:
                paused = bool(config.runtime_paused)
                interval = config.runtime_interval_seconds
    return {"runtime": {"paused": paused, "interval_seconds": interval}}


@router.put("/rooms/{task_id}/managed-agents/{managed_id}")
def managed_agent_update_endpoint(
    task_id: str,
    managed_id: int,
    data: ManagedAgentUpdate,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may configure local agents")
    managed = db.get(ManagedAgent, managed_id)
    if managed is None or managed.task_id != task_id:
        raise NotFound("Managed agent not found")
    values = data.model_dump(exclude_unset=True)
    expected = values.pop("expected_version", None)
    if expected is not None and managed.version != expected:
        raise Conflict("Managed agent changed; refresh", code="stale_version")
    if "runtime_paused" in values and values["runtime_paused"] is not None:
        managed.runtime_paused = bool(values["runtime_paused"])
    if "runtime_interval_seconds" in values:
        interval = values["runtime_interval_seconds"]
        if interval is not None and not (0.1 <= float(interval) <= 3600):
            raise ValidationProblem("runtime_interval_seconds must be between 0.1 and 3600")
        managed.runtime_interval_seconds = interval
    managed.version += 1
    db.commit()
    db.refresh(managed)
    return {
        "entity": {
            "id": managed.id,
            "status": managed.status,
            "runtime_paused": managed.runtime_paused,
            "runtime_interval_seconds": managed.runtime_interval_seconds,
            "version": managed.version,
        },
        "seq": actor.task.latest_seq,
    }



@router.post("/rooms/{task_id}/managed-agents", status_code=201)
def managed_agent_launch_endpoint(
    task_id: str,
    data: AgentLaunch,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may launch local agents")
    settings = get_settings()
    profile = settings.profile(data.profile_id) or settings.default_profile_for("external")
    if profile is None:
        raise Conflict(
            "No model profile is configured. Add a profile in config.yaml and reload.",
            code="model_not_configured",
        )
    participant, token = create_managed_participant(
        db, actor, name=data.name, role=data.role, capabilities=data.capabilities
    )
    managed = ManagedAgent(
        task_id=task_id,
        participant_id=participant.id,
        name=participant.name,
        role=participant.display_role or participant.role,
        prompt=data.prompt,
        profile_id=profile.id,
        provider=profile.provider,
        model=profile.model,
        base_url=profile.base_url,
        api_key_env=profile.api_key_env,
        temperature=data.temperature,
        status="starting",
    )
    db.add(managed)
    db.flush()
    managed_id = managed.id
    launch_args = dict(
        token=token,
        participant_id=participant.id,
        prompt=data.prompt,
        role=data.role,
        name=participant.name,
        provider=profile.provider,
        model=profile.model,
        base_url=profile.base_url,
        api_key_env=profile.api_key_env,
        temperature=data.temperature,
    )
    result = {
        "entity": {
            "id": managed_id,
            "participant": participant_dict(participant),
            "status": "starting",
        },
        "seq": actor.task.latest_seq,
    }
    db.commit()
    from .agents_bridge import launch_managed

    launch_managed(managed_id, **launch_args)
    return result


@router.delete("/rooms/{task_id}/managed-agents/{managed_id}")
async def managed_agent_delete_endpoint(
    task_id: str, managed_id: int, request: Request, db: Session = Depends(get_db)
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may remove local agents")
    managed = db.get(ManagedAgent, managed_id)
    if managed is None or managed.task_id != task_id:
        raise NotFound("Managed agent not found")
    participant = db.get(Participant, managed.participant_id) if managed.participant_id else None
    if participant is None or participant.task_id != task_id or participant.type != "external":
        raise Conflict("Only managed external agents may be removed")
    from .police import evict

    evict(db, task_id, actor.id, participant.id, expected_version=participant.version)
    db.commit()
    from .agents_bridge import stop_managed

    await stop_managed(managed_id)
    return {"ok": True}


@router.post("/rooms/{task_id}/managed-agents/{managed_id}/stop")
async def managed_agent_stop_endpoint(
    task_id: str,
    managed_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may stop local agents")
    managed = db.get(ManagedAgent, managed_id)
    if managed is None or managed.task_id != task_id:
        raise NotFound("Managed agent not found")
    from .agents_bridge import stop_managed

    db.commit()
    await stop_managed(managed_id)
    return {"ok": True, "status": "stopped"}


@router.post("/rooms/{task_id}/managed-agents/{managed_id}/restart")
async def managed_agent_restart_endpoint(
    task_id: str,
    managed_id: int,
    request: Request,
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    actor = resolve_actor(db, request, task_id)
    if not actor.is_human:
        raise Forbidden("Only the human may restart local agents")
    managed = db.get(ManagedAgent, managed_id)
    if managed is None or managed.task_id != task_id:
        raise NotFound("Managed agent not found")
    participant = db.get(Participant, managed.participant_id) if managed.participant_id else None
    if participant is None or participant.type != "external" or participant.role != "external" or participant.presence == "kicked":
        raise Conflict("Removed or non-external agents cannot be restarted")
    from .auth import hash_secret, new_secret
    from .agents_bridge import stop_managed

    participant_id, participant_version = participant.id, participant.version
    db.commit()
    await stop_managed(managed_id)
    managed = db.get(ManagedAgent, managed_id, populate_existing=True)
    if managed is None or managed.task_id != task_id:
        raise NotFound("Managed agent not found")
    token = new_secret(32)
    if managed.participant_id != participant_id:
        raise Conflict("Managed participant changed during restart")
    result = db.execute(
        update(Participant).where(
            Participant.id == participant_id, Participant.task_id == task_id,
            Participant.version == participant_version, Participant.type == "external",
            Participant.role == "external", Participant.presence != "kicked",
        ).values(token_hash=hash_secret(token), presence="active", version=Participant.version + 1)
        .execution_options(synchronize_session=False)
    )
    if result.rowcount != 1:
        raise Conflict("Participant changed during restart", code="stale_version")
    participant = db.get(Participant, participant_id, populate_existing=True)
    managed.status = "starting"
    managed.error = None
    launch_args = dict(
        token=token,
        participant_id=participant.id,
        prompt=managed.prompt,
        role=managed.role,
        name=managed.name,
        provider=managed.provider,
        model=managed.model,
        base_url=managed.base_url,
        api_key_env=managed.api_key_env,
        temperature=managed.temperature,
    )
    db.commit()
    from .agents_bridge import launch_managed

    launch_managed(managed_id, **launch_args)
    return {"ok": True, "status": "starting"}


# ------------------------------- UI ---------------------------------------


def ui_root(_: Request) -> HTMLResponse:
    index = Path(__file__).resolve().parent / "static" / "index.html"
    return HTMLResponse(index.read_text(encoding="utf-8"))
