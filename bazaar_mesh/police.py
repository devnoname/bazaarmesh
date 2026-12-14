"""Non-destructive participant discipline. Callers own the transaction.

Authorization is checked against freshly loaded database rows, never display roles or
caller-provided participant objects. These functions do not commit.

Built-in police eviction remains disabled: the constitution prohibits automatic
inactivity-based eviction, and warning age alone cannot establish disconnection,
intervening activity, or a human pause. Enabling it would require authoritative
activity and pause evidence, serialized with every relevant writer, as well as
protection, warning, authority and non-destructive transition checks. Human-initiated
removal remains a separate explicit action.
"""
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .auth import hash_secret, new_secret
from .errors import Conflict, Forbidden, NotFound, ValidationProblem
from .events import append_event
from .models import BrowserSession, Participant, PoliceImmunity, PoliceWarning, Task, WorkItem, utcnow


def _audit(db: Session, task_id: str, actor_id: int, event: str, entity_id: int, **payload) -> None:
    task = db.get(Task, task_id)
    append_event(db, task, event, actor_id=actor_id, entity_type="participant", entity_id=entity_id, payload=payload)
    db.flush()


def _participant(db: Session, task_id: str, participant_id: int) -> Participant:
    participant = db.scalar(select(Participant).where(Participant.task_id == task_id, Participant.id == participant_id).with_for_update().execution_options(populate_existing=True))
    if participant is None:
        raise NotFound("participant not found")
    return participant


def _actor(db: Session, task_id: str, actor_id: int, *, police: bool = False) -> Participant:
    # Serialize disciplinary actions even on SQLite, where FOR UPDATE is ignored.
    db.execute(update(Task).where(Task.id == task_id).values(latest_seq=Task.latest_seq))
    task = db.scalar(select(Task).where(Task.id == task_id).with_for_update().execution_options(populate_existing=True))
    if task is None:
        raise NotFound("room not found")
    actor = _participant(db, task_id, actor_id)
    if actor.presence != "active":
        raise Forbidden("actor is not active")
    if task.state != "open":
        raise Conflict("room must be open", code=task.state)
    if not ((actor.type == 'human' and actor.role == 'human') or (police and actor.type == 'builtin' and actor.role == 'police')):
        raise Forbidden("action requires the human or trusted police" if police else "action requires the human")
    return actor


def _target(db: Session, task_id: str, participant_id: int) -> Participant:
    target = _participant(db, task_id, participant_id)
    if target.type != 'external' or target.role in {'human', 'meta', 'coder', 'upstart', 'police'}:
        raise Forbidden("only ordinary external participants may be evicted")
    return target


def warn(db: Session, task_id: str, actor_id: int, participant_id: int, reason: str) -> PoliceWarning:
    _actor(db, task_id, actor_id, police=True)
    target = _target(db, task_id, participant_id)
    if target.presence != 'active':
        raise Conflict("participant is not active")
    if not reason.strip():
        raise ValidationProblem("reason is required")
    warning = PoliceWarning(task_id=task_id, participant_id=participant_id, issued_by=actor_id, reason=reason.strip())
    db.add(warning)
    db.flush()
    _audit(db, task_id, actor_id, 'police.warning', participant_id, warning_id=warning.id, reason=warning.reason)
    return warning


def resolve(db: Session, task_id: str, actor_id: int, warning_id: int) -> PoliceWarning:
    _actor(db, task_id, actor_id, police=True)
    warning = db.scalar(select(PoliceWarning).where(PoliceWarning.task_id == task_id, PoliceWarning.id == warning_id).with_for_update())
    if warning is None:
        raise NotFound("warning not found")
    if warning.resolved_at is not None or warning.evicted_at is not None:
        raise Conflict("warning is already resolved")
    warning.resolved_at = utcnow()
    warning.resolved_by = actor_id
    db.flush()
    _audit(db, task_id, actor_id, 'police.warning_resolved', warning.participant_id, warning_id=warning.id)
    return warning


def set_immunity(db: Session, task_id: str, actor_id: int, participant_id: int, enabled: bool) -> None:
    _actor(db, task_id, actor_id)
    _target(db, task_id, participant_id)
    active = db.scalars(select(PoliceImmunity).where(PoliceImmunity.task_id == task_id, PoliceImmunity.participant_id == participant_id, PoliceImmunity.revoked_at.is_(None)).with_for_update()).all()
    if enabled and not active:
        db.add(PoliceImmunity(task_id=task_id, participant_id=participant_id, granted_by=actor_id))
    elif not enabled:
        for immunity in active:
            immunity.revoked_at = utcnow()
    db.flush()
    if bool(active) != enabled:
        _audit(db, task_id, actor_id, 'police.immunity', participant_id, enabled=enabled)


def evict(db: Session, task_id: str, actor_id: int, participant_id: int, *, expected_version: int, warning_id: int | None = None) -> Participant:
    actor = _actor(db, task_id, actor_id, police=True)
    target = _target(db, task_id, participant_id)
    if expected_version is None or target.version != expected_version:
        raise Conflict("stale participant version", code="stale_version")
    if target.presence != 'active':
        raise Conflict("participant is not active")
    if actor.type == 'builtin':
        raise Forbidden("Police eviction is unavailable until safeguards are complete")
    warning = None
    if warning_id is not None:
        warning = db.scalar(select(PoliceWarning).where(
            PoliceWarning.id == warning_id, PoliceWarning.task_id == task_id,
            PoliceWarning.participant_id == participant_id,
        ).with_for_update())
        if warning is None:
            raise NotFound("warning not found")
        if warning.resolved_at is not None or warning.evicted_at is not None:
            raise Conflict("warning is already resolved")
    result = db.execute(update(Participant).where(Participant.id == participant_id, Participant.task_id == task_id, Participant.version == target.version, Participant.presence == 'active').values(presence='kicked', token_hash=None, version=Participant.version + 1, updated_at=utcnow()).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise Conflict("stale participant version", code="stale_version")
    now = utcnow()
    if warning is not None:
        warning.evicted_at = now
    db.execute(update(BrowserSession).where(BrowserSession.task_id == task_id, BrowserSession.participant_id == participant_id, BrowserSession.revoked_at.is_(None)).values(revoked_at=now))
    db.execute(update(WorkItem).where(WorkItem.task_id == task_id, WorkItem.participant_id == participant_id, WorkItem.kind == 'work', WorkItem.status == 'open').values(status='abandoned', version=WorkItem.version + 1, updated_at=now))
    db.flush()
    db.refresh(target)
    _audit(db, task_id, actor_id, 'police.evicted', participant_id, warning_id=warning_id)
    return target


def restore(db: Session, task_id: str, actor_id: int, participant_id: int, *, expected_version: int) -> tuple[Participant, str]:
    _actor(db, task_id, actor_id)
    target = _target(db, task_id, participant_id)
    if expected_version is None or target.version != expected_version:
        raise Conflict("stale participant version", code="stale_version")
    if target.presence != 'kicked':
        raise Conflict("participant is not evicted")
    token = new_secret()
    result = db.execute(update(Participant).where(Participant.id == participant_id, Participant.task_id == task_id, Participant.version == expected_version, Participant.presence == 'kicked').values(presence='active', token_hash=hash_secret(token), version=Participant.version + 1, updated_at=utcnow()).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise Conflict("stale participant version", code="stale_version")
    for warning in db.scalars(select(PoliceWarning).where(PoliceWarning.task_id == task_id, PoliceWarning.participant_id == participant_id, PoliceWarning.restored_at.is_(None))):
        warning.restored_at = utcnow()
        if warning.resolved_at is None:
            warning.resolved_at = warning.restored_at
            warning.resolved_by = actor_id
    db.flush()
    db.refresh(target)
    _audit(db, task_id, actor_id, 'police.restored', participant_id)
    return target, token
