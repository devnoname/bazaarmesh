"""Transactional room event journal and idempotency helpers."""

from __future__ import annotations

import hashlib
import json
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .errors import Conflict
from .models import Event, IdempotencyRecord, Task


def _canonical(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def request_hash(payload: Any) -> str:
    return hashlib.sha256(_canonical(payload).encode("utf-8")).hexdigest()


def next_seq(session: Session, task: Task) -> int:
    """Allocate the next room sequence through the task row, inside the current transaction."""
    result = session.execute(
        update(Task)
        .where(Task.id == task.id)
        .values(latest_seq=Task.latest_seq + 1, updated_at=datetime.now(UTC))
        .returning(Task.latest_seq)
    )
    seq = int(result.scalar_one())
    task.latest_seq = seq
    return seq


def append_event(
    session: Session,
    task: Task,
    event_type: str,
    *,
    actor_id: int | None = None,
    entity_type: str | None = None,
    entity_id: int | str | None = None,
    payload: dict[str, Any] | None = None,
    seq: int | None = None,
) -> Event:
    seq = seq or next_seq(session, task)
    event = Event(
        task_id=task.id,
        seq=seq,
        type=event_type,
        actor_id=actor_id,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id is not None else None,
        payload=payload or {},
    )
    session.add(event)
    return event


def get_idempotent(
    session: Session, task_id: str, key: str | None, actor_id: int | None, endpoint: str, payload: Any
) -> dict[str, Any] | None:
    if not key:
        return None
    record = session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.task_id == task_id,
            IdempotencyRecord.key == key,
            IdempotencyRecord.actor_id == actor_id,
        )
    )
    if record is None:
        return None
    if record.endpoint != endpoint or record.request_hash != request_hash(payload):
        raise Conflict(
            "This Idempotency-Key was already used for a different operation",
            code="idempotency_conflict",
        )
    return record.response_json


def save_idempotent(
    session: Session,
    task_id: str,
    key: str | None,
    actor_id: int | None,
    endpoint: str,
    payload: Any,
    response: dict[str, Any],
    *,
    status_code: int = 200,
) -> None:
    if not key:
        return
    existing = session.scalar(
        select(IdempotencyRecord).where(
            IdempotencyRecord.task_id == task_id,
            IdempotencyRecord.key == key,
            IdempotencyRecord.actor_id == actor_id,
        )
    )
    if existing is not None:
        if existing.endpoint != endpoint or existing.request_hash != request_hash(payload):
            raise Conflict("Idempotency key conflict", code="idempotency_conflict")
        return
    session.add(
        IdempotencyRecord(
            task_id=task_id,
            actor_id=actor_id,
            key=key,
            endpoint=endpoint,
            request_hash=request_hash(payload),
            response_json=response,
            status_code=status_code,
        )
    )
