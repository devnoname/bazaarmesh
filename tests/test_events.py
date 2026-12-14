"""The event journal is the live-update source; idempotency is transactional."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from bazaar_mesh import services
from bazaar_mesh.db import new_session
from bazaar_mesh.errors import Conflict
from bazaar_mesh.events import (
    get_idempotent,
    next_seq,
    request_hash,
    save_idempotent,
)
from bazaar_mesh.models import Event, Message
from tests.conftest import actor_for


def test_every_sequence_is_allocated_once_and_shared_with_its_message(db, room):
    human = actor_for(room, "human")
    start = room.task.latest_seq
    first = services.say(db, human, "hello")
    second = services.say(db, human, "again")
    db.commit()
    assert {first.seq, second.seq} == {start + 1, start + 2}
    assert room.task.latest_seq == start + 2

    events = list(
        db.scalars(
            select(Event).where(Event.task_id == room.task.id).order_by(Event.seq)
        ).all()
    )
    assert [event.seq for event in events] == list(range(1, start + 3))
    assert events[0].type == "room.created"
    assert events[-1].type == "message.created"


def test_list_events_resumes_after_a_sequence(db, room):
    human = actor_for(room, "human")
    services.say(db, human, "one")
    services.say(db, human, "two")
    db.commit()
    events = services.list_events(db, room.task.id, after=1)
    assert events
    assert all(event["seq"] > 1 for event in events)
    assert [event["seq"] for event in events] == sorted(event["seq"] for event in events)
    assert services.list_events(db, room.task.id, after=room.task.latest_seq) == []


def test_snapshot_sequence_matches_the_latest_event(db, room):
    human = actor_for(room, "human")
    services.say(db, human, "hello")
    db.commit()
    snapshot = services.build_snapshot(db, room.task, history=10)
    assert snapshot["snapshot_seq"] == room.task.latest_seq
    assert snapshot["noise"][-1]["seq"] == room.task.latest_seq


def test_idempotency_is_scoped_by_actor_key_and_payload(db, room):
    human = actor_for(room, "human")
    payload = {"body": "hello"}
    assert get_idempotent(db, room.task.id, "key-1", human.id, "say", payload) is None
    save_idempotent(db, room.task.id, "key-1", human.id, "say", payload, {"ok": True})
    db.commit()
    assert get_idempotent(db, room.task.id, "key-1", human.id, "say", payload) == {"ok": True}

    with pytest.raises(Conflict) as caught:
        get_idempotent(db, room.task.id, "key-1", human.id, "say", {"body": "different"})
    assert caught.value.code == "idempotency_conflict"

    with pytest.raises(Conflict):
        get_idempotent(db, room.task.id, "key-1", human.id, "other-endpoint", payload)

    # A different participant may use the same key for its own operation.
    assert get_idempotent(db, room.task.id, "key-1", room.meta.id, "say", payload) is None
    assert request_hash(payload) == request_hash({"body": "hello"})


def test_duplicate_save_does_not_overwrite_the_first_response(db, room):
    human = actor_for(room, "human")
    payload = {"body": "hello"}
    save_idempotent(db, room.task.id, "key-2", human.id, "say", payload, {"first": True})
    save_idempotent(db, room.task.id, "key-2", human.id, "say", payload, {"second": True})
    db.commit()
    assert get_idempotent(db, room.task.id, "key-2", human.id, "say", payload) == {"first": True}


def test_concurrent_answer_loses_honestly(db, room):
    meta = actor_for(room, "meta")
    question = services.ask(
        db,
        meta,
        body="Which adapter?",
        target_type="human",
        target_participant_id=None,
    )
    db.commit()

    first = db
    second = new_session()
    try:
        q1 = first.get(services.Question, question.id)
        q2 = second.get(services.Question, question.id)
        human1 = first.get(services.Participant, room.human.id)
        human2 = second.get(services.Participant, room.human.id)
        task2 = services.get_task(second, room.task.id)

        services.answer_question(
            first,
            services.Actor(participant=human1, task=services.get_task(first, room.task.id)),
            q1,
            "First answer",
        )
        first.commit()

        with pytest.raises(Conflict) as caught:
            services.answer_question(
                second,
                services.Actor(participant=human2, task=task2),
                q2,
                "Second answer",
            )
        assert caught.value.code == "stale_version"
        second.rollback()
    finally:
        second.close()

    db.expire_all()
    fresh = db.get(services.Question, question.id)
    assert fresh.status == "answered"
    assert fresh.answer_body == "First answer"


def test_task_sequence_is_advanced_by_the_database(db, room):
    human = actor_for(room, "human")
    first = next_seq(db, room.task)
    second = next_seq(db, room.task)
    db.commit()
    assert second == first + 1
    row = db.get(services.Task, room.task.id)
    assert row.latest_seq == second
