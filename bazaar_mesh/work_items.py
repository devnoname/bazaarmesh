"""Work item validation, persistence, and shared room projection."""
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from .errors import Conflict, Forbidden, NotFound, ValidationProblem
from .events import append_event
from .models import Participant, WorkItem, utcnow
from .permissions import Actor, PROPOSE_IDEA, require
from .schemas import iso


class WorkItemCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    kind: Literal["todo", "work", "vacancy"]
    title: str = Field(min_length=1, max_length=240)
    body: str = ""
    participant_id: int | None = None
    desired_capabilities: list[str] = Field(default_factory=list)
    related_entity_type: str | None = Field(default=None, max_length=64)
    related_entity_id: str | None = Field(default=None, max_length=64)


class WorkItemPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_version: int = Field(ge=1)
    title: str | None = Field(default=None, min_length=1, max_length=240)
    body: str | None = None
    participant_id: int | None = None
    status: Literal["open", "completed", "withdrawn"] | None = None
    desired_capabilities: list[str] | None = None
    related_entity_type: str | None = Field(default=None, max_length=64)
    related_entity_id: str | None = Field(default=None, max_length=64)


def item_dict(item: WorkItem) -> dict:
    return {"id": item.id, "task_id": item.task_id, "kind": item.kind,
            "title": item.title, "body": item.body, "author_id": item.author_id,
            "participant_id": item.participant_id, "status": item.status,
            "desired_capabilities": item.desired_capabilities, "related_entity_type": item.related_entity_type,
            "related_entity_id": item.related_entity_id, "version": item.version,
            "created_at": iso(item.created_at), "updated_at": iso(item.updated_at)}


def list_items(db: Session, task_id: str) -> list[WorkItem]:
    return list(db.scalars(select(WorkItem).where(WorkItem.task_id == task_id).order_by(WorkItem.id)).all())


def projection(db: Session, task_id: str) -> dict:
    sections = {"todo": [], "work": [], "vacancies": []}
    for item in list_items(db, task_id):
        sections["vacancies" if item.kind == "vacancy" else item.kind].append(item_dict(item))
    return sections


def validate_values(db: Session, actor: Actor, kind: str, values: dict) -> None:
    if "title" in values:
        if not values["title"] or not values["title"].strip():
            raise ValidationProblem("Title cannot be empty")
        values["title"] = values["title"].strip()
    for field in ("body", "status", "desired_capabilities"):
        if field in values and values[field] is None:
            raise ValidationProblem(f"{field} cannot be null")
    participant_id = values.get("participant_id")
    if participant_id is not None:
        if kind != "work":
            raise ValidationProblem("Only work items can have a participant")
        if not db.scalar(select(Participant.id).where(Participant.id == participant_id, Participant.task_id == actor.task.id)):
            raise ValidationProblem("Participant not found in room")


def create_item(db: Session, actor: Actor, data: WorkItemCreate) -> WorkItem:
    require(actor, PROPOSE_IDEA)
    values = data.model_dump()
    validate_values(db, actor, data.kind, values)
    item = WorkItem(task_id=actor.task.id, author_id=actor.id, status="open", **values)
    db.add(item)
    db.flush()
    append_event(db, actor.task, "work_item.created", actor_id=actor.id, entity_type="work_item", entity_id=item.id, payload={"item": item_dict(item)})
    db.flush()
    return item


def patch_item(db: Session, actor: Actor, item_id: int, data: WorkItemPatch) -> WorkItem:
    require(actor, PROPOSE_IDEA)
    item = db.scalar(select(WorkItem).where(WorkItem.task_id == actor.task.id, WorkItem.id == item_id))
    if item is None:
        raise NotFound("Work item not found")
    if not actor.is_human and item.author_id != actor.id:
        raise Forbidden("Only the author or human may edit this work item")
    values = data.model_dump(exclude_unset=True, exclude={"expected_version"})
    if not values:
        raise ValidationProblem("No changes supplied")
    validate_values(db, actor, item.kind, values)
    values.update(version=WorkItem.version + 1, updated_at=utcnow())
    result = db.execute(update(WorkItem).where(WorkItem.id == item.id, WorkItem.task_id == actor.task.id, WorkItem.version == data.expected_version).values(**values).execution_options(synchronize_session=False))
    if result.rowcount != 1:
        raise Conflict("Work item version mismatch", code="version_conflict")
    db.expire(item)
    append_event(db, actor.task, "work_item.updated", actor_id=actor.id, entity_type="work_item", entity_id=item.id, payload={"item": item_dict(item)})
    db.flush()
    return item
