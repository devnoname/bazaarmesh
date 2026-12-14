"""Read-only, room-scoped public entity projections."""
from sqlalchemy import select

from .errors import NotFound
from .models import Decision, Dispute, Idea, Message, OracleCall, Participant, Question, Release, WorkItem
from .schemas import decision_dict, dispute_dict, idea_dict, message_dict, oracle_dict, participant_dict, question_dict, release_dict
from .services import participants_map, read_noise
from .work_items import item_dict


ENTITIES = {
    "messages": (Message, message_dict),
    "questions": (Question, question_dict),
    "ideas": (Idea, idea_dict),
    "disputes": (Dispute, dispute_dict),
    "decisions": (Decision, decision_dict),
    "participants": (Participant, participant_dict),
    "releases": (Release, release_dict),
    "oracle-calls": (OracleCall, None),
    "work-items": (WorkItem, item_dict),
    "work_items": (WorkItem, item_dict),
}


def read_entity(db, task, kind, entity_id):
    if kind not in ENTITIES:
        raise NotFound("Entity not found")
    model, serializer = ENTITIES[kind]
    row = db.scalar(select(model).where(model.id == entity_id, model.task_id == task.id))
    if row is None:
        raise NotFound("Entity not found")
    if kind == "oracle-calls":
        return oracle_dict(row, task, False)["latest"]
    if kind in {"messages", "questions", "ideas", "disputes", "decisions"}:
        return serializer(row, participants_map(db, task.id))
    return serializer(row)


def read_messages(db, task, limit=30, before_id=None):
    people = participants_map(db, task.id)
    rows = read_noise(db, task.id, limit=max(1, min(limit, 200)), before_id=before_id)
    return {"messages": [message_dict(row, people) for row in rows]}
