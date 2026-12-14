"""Thin MCP tool layer over the same domain services as REST."""

from __future__ import annotations

from typing import Any
from urllib.parse import parse_qs

from mcp.server.mcpserver import Context, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy import select, update

from bazaar_mesh.config import get_settings
from bazaar_mesh.db import session_scope
from bazaar_mesh.errors import AppError, Unauthorized
from bazaar_mesh.events import get_idempotent, save_idempotent
from bazaar_mesh.models import Message, Participant, Question, Task
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import (
    dispute_dict,
    idea_dict,
    message_dict,
    participant_dict,
    question_dict,
    release_dict,
)
from bazaar_mesh.services import (
    answer_question,
    ask as ask_service,
    build_snapshot,
    create_oracle_call,
    get_task,
    heartbeat as heartbeat_service,
    join_room,
    leave_room,
    open_dispute as open_dispute_service,
    participants_map,
    read_noise,
    propose_idea as propose_idea_service,
    say as say_service,
    withdraw_question as withdraw_question_service,
)
from agents.runtime import get_runtime_manager

mcp = MCPServer(
    name="bazaar mesh",
    version="0.1.0",
    instructions=(
        "Coordinate through the room snapshot. get_snapshot returns the current snapshot in one "
        "request. Chat is bazaar noise; active decisions, blocking questions, stop requests, "
        "and oracle waiting state remain visible independently. The human has final authority."
    ),
)


def _token_from_context(ctx: Context) -> str:
    headers = ctx.headers or {}
    authorization = headers.get("authorization") or headers.get("Authorization")
    if authorization:
        scheme, _, value = authorization.partition(" ")
        if scheme.lower() == "bearer" and value.strip():
            return value.strip()
    # A query token is accepted for simple local MCP clients, but Authorization is preferred.
    request = getattr(ctx.request_context, "request", None)
    if request is not None:
        values = parse_qs(str(getattr(request, "url", "")))
        token = (values.get("token") or [None])[0]
        if token:
            return token
    raise ToolError("Authentication required: send Authorization: Bearer <participant-token>")


def _actor(db: Any, ctx: Context) -> Actor:
    from bazaar_mesh.auth import hash_secret

    token = _token_from_context(ctx)
    participant = db.scalar(
        select(Participant).where(Participant.token_hash == hash_secret(token))
    )
    if participant is None:
        raise ToolError("Invalid participant token")
    if participant.presence != "active":
        raise ToolError(f"Participant presence is {participant.presence}, not active")
    task = get_task(db, participant.task_id)
    return Actor(participant=participant, task=task)


def _error(exc: Exception) -> ToolError:
    if isinstance(exc, AppError):
        return ToolError(f"{exc.code}: {exc.message}")
    return ToolError(str(exc)[:1000])


def _idempotency(
    db: Any,
    actor: Actor,
    endpoint: str,
    key: str | None,
    payload: dict[str, Any],
) -> dict[str, Any] | None:
    if not key:
        return None
    return get_idempotent(db, actor.task.id, key, actor.id, endpoint, payload)


def _save(
    db: Any,
    actor: Actor,
    endpoint: str,
    key: str | None,
    payload: dict[str, Any],
    response: dict[str, Any],
) -> None:
    save_idempotent(db, actor.task.id, key, actor.id, endpoint, payload, response)


# Police tools use authenticated participant identity; the domain rechecks authorization.
@mcp.tool()
async def police_warn(participant_id: int, reason: str, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    from bazaar_mesh.police import warn
    from bazaar_mesh.api import _police_warning_dict
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            return {'warning': _police_warning_dict(warn(db, actor.task.id, actor.id, participant_id, reason))}
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def police_resolve(warning_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    from bazaar_mesh.police import resolve
    from bazaar_mesh.api import _police_warning_dict
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            return {'warning': _police_warning_dict(resolve(db, actor.task.id, actor.id, warning_id))}
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def police_immunity(participant_id: int, enabled: bool, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    from bazaar_mesh.police import set_immunity
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            set_immunity(db, actor.task.id, actor.id, participant_id, enabled)
            return {'enabled': enabled}
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def police_evict(participant_id: int, warning_id: int | None = None, expected_version: int | None = None, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    from bazaar_mesh.police import evict
    from bazaar_mesh.models import ManagedAgent
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            participant = evict(db, actor.task.id, actor.id, participant_id, warning_id=warning_id, expected_version=expected_version)
            managed_ids = list(db.scalars(select(ManagedAgent.id).where(ManagedAgent.task_id == actor.task.id, ManagedAgent.participant_id == participant_id)))
            result = {'participant': participant_dict(participant)}
        for managed_id in managed_ids:
            await get_runtime_manager().stop_managed_async(managed_id)
        return result
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def police_restore(participant_id: int, expected_version: int | None = None, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    from bazaar_mesh.police import restore
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            participant, token = restore(db, actor.task.id, actor.id, participant_id, expected_version=expected_version)
            return {'participant': participant_dict(participant), 'token': token}
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def join(
    task_id: str,
    task_key: str,
    name: str,
    role: str = "reviewer",
    capabilities: list[str] | None = None,
) -> dict[str, Any]:
    """Join a room as an ordinary external participant and receive a participant token."""
    try:
        with session_scope() as db:
            task = get_task(db, task_id)
            participant, token = join_room(
                db,
                task,
                task_key=task_key,
                name=name,
                role=role,
                capabilities=capabilities or [],
            )
            return {
                "token": token,
                "participant": participant_dict(participant),
                "task_id": task.id,
            }
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_bazaar(history: int = 30, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Fetch the participant-facing bazaar as structured data and compact Markdown."""
    from bazaar_mesh.bazaar import build_bazaar

    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            return build_bazaar(db, actor.task, max(1, min(history, get_settings().history_max)))
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_room_document(ctx: Context[Any, Any] = None) -> dict[str, str]:
    """Read the human-maintained public room document."""
    from bazaar_mesh.room_document import read_document

    try:
        with session_scope() as db:
            room_id = _actor(db, ctx).task.id
        return {"content": read_document(get_settings(), room_id)}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_snapshot(history: int = 30, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Fetch the complete current room snapshot. Recent chat defaults to the latest 30 messages."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            return build_snapshot(
                db,
                actor.task,
                history=max(1, min(history, 500)),
                runtimes=get_runtime_manager().get_runtimes(actor.task.id),
                include_management=False,
            )
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_messages(
    limit: int = 30, before_id: int | None = None, ctx: Context[Any, Any] = None
) -> dict[str, Any]:
    """Read bazaar noise, newest last. Use before_id for additional history."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            people = participants_map(db, actor.task.id)
            rows = read_noise(db, actor.task.id, limit=max(1, min(limit, 200)), before_id=before_id)
            return {"messages": [message_dict(m, people) for m in rows]}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_message(message_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read one immutable message by id."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            message = db.scalar(
                select(Message).where(
                    Message.id == message_id, Message.task_id == actor.task.id
                )
            )
            if message is None:
                raise ToolError("Message not found")
            return message_dict(message, participants_map(db, actor.task.id))
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_participants(ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """List current participants with explicit presence and runtime state."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            people = participants_map(db, actor.task.id)
            runtimes = get_runtime_manager().get_runtimes(actor.task.id)
            return {
                "participants": [
                    participant_dict(p, runtimes) for p in sorted(people.values(), key=lambda x: x.id)
                ]
            }
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_releases(limit: int = 10, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """List published project releases."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            from bazaar_mesh.models import Release

            rows = list(
                db.scalars(
                    select(Release)
                    .where(Release.task_id == actor.task.id)
                    .order_by(Release.id.desc())
                    .limit(max(1, min(limit, 100)))
                ).all()
            )
            return {"releases": [release_dict(r) for r in rows]}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


def _read_detail(kind: str, entity_id: int, ctx: Context[Any, Any]) -> dict[str, Any]:
    from bazaar_mesh.entity_reads import read_entity

    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            return read_entity(db, actor.task, kind, entity_id)
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def get_question(question_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room question by id."""
    return _read_detail("questions", question_id, ctx)


@mcp.tool()
async def get_idea(idea_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room idea by id."""
    return _read_detail("ideas", idea_id, ctx)


@mcp.tool()
async def get_dispute(dispute_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room dispute by id."""
    return _read_detail("disputes", dispute_id, ctx)


@mcp.tool()
async def get_decision(decision_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room decision by id."""
    return _read_detail("decisions", decision_id, ctx)


@mcp.tool()
async def get_participant(participant_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room participant by id."""
    return _read_detail("participants", participant_id, ctx)


@mcp.tool()
async def get_release(release_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room release by id."""
    return _read_detail("releases", release_id, ctx)


@mcp.tool()
async def get_oracle_call(oracle_call_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read public details of a room oracle call by id."""
    return _read_detail("oracle-calls", oracle_call_id, ctx)


@mcp.tool()
async def create_work_item(
    kind: str, title: str, body: str = "", participant_id: int | None = None,
    desired_capabilities: list[str] | None = None, related_entity_type: str | None = None,
    related_entity_id: str | None = None, ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Publish a room-scoped todo, work, or vacancy signal."""
    from bazaar_mesh.work_items import WorkItemCreate, create_item, item_dict

    try:
        data = WorkItemCreate(kind=kind, title=title, body=body, participant_id=participant_id,
                              desired_capabilities=desired_capabilities or [],
                              related_entity_type=related_entity_type, related_entity_id=related_entity_id)
        with session_scope() as db:
            actor = _actor(db, ctx)
            item = create_item(db, actor, data)
            return {"entity": item_dict(item), "seq": actor.task.latest_seq}
    except Exception as exc:
        raise _error(exc) from exc


@mcp.tool()
async def get_work_item(work_item_id: int, ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read a room work item by id."""
    return _read_detail("work-items", work_item_id, ctx)


@mcp.tool()
async def get_oracle(ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Read the latest public oracle result for the room, without internal diagnostics."""
    from bazaar_mesh.models import OracleCall
    from bazaar_mesh.services import config_ready, oracle_config as get_oracle_config

    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            task = actor.task
            call = db.scalar(
                select(OracleCall)
                .where(OracleCall.task_id == task.id)
                .order_by(OracleCall.id.desc())
                .limit(1)
            )
            oracle_cfg = get_oracle_config(db, task.id)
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
                "configured": bool(oracle_cfg and config_ready(oracle_cfg)),
                "budget_usd": task.oracle_budget_usd,
                "spent_usd": round(task.oracle_spent_usd, 6),
                "remaining_usd": round(max(0.0, task.oracle_budget_usd - task.oracle_spent_usd), 6),
                "latest": latest,
            }
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def say(
    body: str, idempotency_key: str | None = None, ctx: Context[Any, Any] = None
) -> dict[str, Any]:
    """Post an immutable chat message."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            payload = {"body": body}
            existing = _idempotency(db, actor, "say", idempotency_key, payload)
            if existing is not None:
                return existing
            message = say_service(db, actor, body)
            response = {
                "message": message_dict(message, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "say", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def ask(
    body: str,
    target_type: str = "human",
    target_participant_id: int | None = None,
    blocking: bool = False,
    reason: str = "",
    suggested_answers: list[str] | None = None,
    source_message_id: int | None = None,
    idempotency_key: str | None = None,
    ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Ask the human, meta, any participant, or a specific participant a question."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            payload = {
                "body": body,
                "target_type": target_type,
                "target_participant_id": target_participant_id,
                "blocking": blocking,
                "reason": reason,
                "suggested_answers": suggested_answers or [],
                "source_message_id": source_message_id,
            }
            existing = _idempotency(db, actor, "ask", idempotency_key, payload)
            if existing is not None:
                return existing
            question = ask_service(
                db,
                actor,
                body=body,
                target_type=target_type,
                target_participant_id=target_participant_id,
                blocking=blocking,
                reason=reason,
                suggested_answers=suggested_answers or [],
                source_message_id=source_message_id,
            )
            response = {
                "question": question_dict(question, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "ask", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def answer(
    question_id: int,
    body: str,
    expected_version: int | None = None,
    idempotency_key: str | None = None,
    ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Answer an eligible open question. The first accepted answer closes it."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            question = db.scalar(
                select(Question).where(
                    Question.id == question_id, Question.task_id == actor.task.id
                )
            )
            if question is None:
                raise ToolError("Question not found")
            payload = {
                "question_id": question_id,
                "body": body,
                "expected_version": expected_version,
            }
            existing = _idempotency(db, actor, "answer", idempotency_key, payload)
            if existing is not None:
                return existing
            updated, message = answer_question(db, actor, question, body, expected_version)
            response = {
                "question": question_dict(updated, participants_map(db, actor.task.id)),
                "message": message_dict(message, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "answer", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def withdraw_question(
    question_id: int, idempotency_key: str | None = None, ctx: Context[Any, Any] = None
) -> dict[str, Any]:
    """Withdraw an obsolete question authored by you."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            question = db.scalar(
                select(Question).where(
                    Question.id == question_id, Question.task_id == actor.task.id
                )
            )
            if question is None:
                raise ToolError("Question not found")
            payload = {"question_id": question_id}
            existing = _idempotency(db, actor, "withdraw_question", idempotency_key, payload)
            if existing is not None:
                return existing
            updated = withdraw_question_service(db, actor, question)
            response = {
                "question": question_dict(updated, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "withdraw_question", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def propose_idea(
    title: str,
    body: str = "",
    idempotency_key: str | None = None,
    ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Propose an idea. Agents independently decide whether to contribute."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            payload = {"title": title, "body": body}
            existing = _idempotency(db, actor, "propose_idea", idempotency_key, payload)
            if existing is not None:
                return existing
            idea = propose_idea_service(db, actor, title=title, body=body)
            response = {
                "idea": idea_dict(idea, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "propose_idea", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def open_dispute(
    subject: str,
    body: str = "",
    idempotency_key: str | None = None,
    ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Open a dispute about a concrete disagreement."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            payload = {"subject": subject, "body": body}
            existing = _idempotency(db, actor, "open_dispute", idempotency_key, payload)
            if existing is not None:
                return existing
            dispute = open_dispute_service(db, actor, subject=subject, body=body)
            response = {
                "dispute": dispute_dict(dispute, participants_map(db, actor.task.id)),
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "open_dispute", idempotency_key, payload, response)
            return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def request_oracle(
    question: str = "",
    idempotency_key: str | None = None,
    ctx: Context[Any, Any] = None,
) -> dict[str, Any]:
    """Consult the oracle without suspending the room. Other agents may only do this while the meta is absent."""
    try:
        call_id = None
        with session_scope() as db:
            actor = _actor(db, ctx)
            payload = {"question": question, "mode": "ordinary"}
            if idempotency_key:
                db.execute(update(Task).where(Task.id == actor.task.id).values(id=Task.id))
            existing = _idempotency(db, actor, "request_oracle", idempotency_key, payload)
            if existing is not None:
                return existing
            call, description = create_oracle_call(
                db, get_settings(), actor, question=question, mode="ordinary"
            )
            call_id = call.id
            response = {
                "oracle_call_id": call.id,
                "status": call.status,
                "context": description,
                "seq": actor.task.latest_seq,
            }
            _save(db, actor, "request_oracle", idempotency_key, payload, response)
        if call_id:
            get_runtime_manager().schedule_oracle(call_id)
        return response
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def heartbeat(ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Update last_seen only. Heartbeats never change presence or authority."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            heartbeat_service(db, actor.participant)
            return {"ok": True, "last_seen": actor.participant.last_seen.isoformat() if actor.participant.last_seen else None}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc


@mcp.tool()
async def leave(ctx: Context[Any, Any] = None) -> dict[str, Any]:
    """Explicitly leave the room. This changes presence; it is not a timeout."""
    try:
        with session_scope() as db:
            actor = _actor(db, ctx)
            participant = leave_room(db, actor)
            return {"ok": True, "presence": participant.presence}
    except Exception as exc:  # noqa: BLE001
        raise _error(exc) from exc
