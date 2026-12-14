"""The human attention inbox is a projection over ordinary room questions."""

from __future__ import annotations

import pytest

from bazaar_mesh import services
from bazaar_mesh.errors import Conflict, Forbidden, ValidationProblem
from tests.conftest import actor_for, join_external


def ask_question(db, room, actor, body, **kwargs):
    if not isinstance(actor, services.Actor):
        actor = services.Actor(participant=actor, task=room.task)
    question = services.ask(
        db,
        actor,
        body=body,
        target_type=kwargs.pop("target_type", "human"),
        target_participant_id=kwargs.pop("target_participant_id", None),
        **kwargs,
    )
    db.flush()
    return question


def test_blocking_questions_come_first_then_creation_order(db, room):
    meta = actor_for(room, "meta")
    first = ask_question(db, room, meta, "First ordinary question")
    blocking = ask_question(
        db,
        room,
        meta,
        "Blocking question",
        blocking=True,
        reason="The checkout slice cannot continue.",
        suggested_answers=["Use the existing schema", "Start over"],
    )
    second = ask_question(db, room, meta, "Second ordinary question")
    db.commit()

    snapshot = services.build_snapshot(db, room.task, history=50)
    ids = [q["id"] for q in snapshot["human_attention"]]
    assert ids == [blocking.id, first.id, second.id]
    assert snapshot["human_attention"][0]["blocking"] is True
    assert snapshot["human_attention"][0]["reason"] == "The checkout slice cannot continue."
    assert snapshot["human_attention"][0]["suggested_answers"] == [
        "Use the existing schema",
        "Start over",
    ]
    assert [q["id"] for q in snapshot["open_questions"]] == [first.id, blocking.id, second.id]


def test_answer_is_a_chat_message_and_moves_to_history(db, room):
    meta = actor_for(room, "meta")
    human = actor_for(room, "human")
    question = ask_question(db, room, meta, "Which adapter should ship?")
    db.commit()

    answered, message = services.answer_question(
        db, human, question, " Ship the existing adapter. ", expected_version=question.version
    )
    db.commit()
    assert answered.status == "answered"
    assert answered.answer_body == "Ship the existing adapter."
    assert answered.version == question.version + 1 or answered.version == 2
    assert message.kind == "chat"

    snapshot = services.build_snapshot(db, room.task, history=50)
    assert snapshot["human_attention"] == []
    assert snapshot["question_history"][0]["id"] == question.id
    assert snapshot["question_history"][0]["answer"] == "Ship the existing adapter."
    assert snapshot["question_history"][0]["answered_by"]["role"] == "human"
    assert snapshot["question_history"][0]["answer_message_id"] == message.id


def test_only_the_human_answers_human_targeted_questions(db, room):
    reviewer, _ = join_external(db, room)
    meta = actor_for(room, "meta")
    question = ask_question(db, room, reviewer, "Can I touch the release tag?")

    with pytest.raises(Forbidden):
        services.answer_question(db, actor_for(room, "coder"), question, "No")
    with pytest.raises(Forbidden):
        services.answer_question(db, meta, question, "No")
    answered, _ = services.answer_question(db, actor_for(room, "human"), question, "No")
    assert answered.status == "answered"


def test_withdraw_is_visible_and_permanent_for_its_author(db, room):
    reviewer, _ = join_external(db, room)
    question = ask_question(db, room, reviewer, "Temporary question")
    withdrawn = services.withdraw_question(
        db, services.Actor(participant=reviewer, task=room.task), question
    )
    db.commit()
    assert withdrawn.status == "withdrawn"
    snapshot = services.build_snapshot(db, room.task)
    assert snapshot["human_attention"] == []
    assert snapshot["question_history"][0]["status"] == "withdrawn"
    assert snapshot["question_history"][0]["withdrawn_by"] == reviewer.id
    with pytest.raises(Forbidden):
        services.withdraw_question(db, services.Actor(participant=reviewer, task=room.task), question)


def test_delegation_to_meta_removes_it_from_the_human_inbox(db, room):
    meta = actor_for(room, "meta")
    human = actor_for(room, "human")
    question = ask_question(db, room, meta, "Can the agents decide this themselves?")
    db.commit()
    delegated = services.delegate_question(db, human, question, expected_version=question.version)
    db.commit()
    assert delegated.target_type == "meta"
    assert delegated.delegated_by == human.id

    snapshot = services.build_snapshot(db, room.task)
    assert snapshot["human_attention"] == []
    assert any(q["id"] == question.id for q in snapshot["open_questions"])
    assert all(q["target_type"] == "meta" for q in snapshot["open_questions"])
    only_meta = [q for q in snapshot["open_questions"] if q["id"] == question.id][0]
    assert only_meta["delegated_by"] == human.id


def test_only_human_questions_can_be_blocking(db, room):
    meta = actor_for(room, "meta")
    with pytest.raises(ValidationProblem):
        ask_question(db, room, meta, "Blocking for meta?", target_type="meta", blocking=True)


def test_question_can_point_at_the_discussion_message(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    message = services.say(db, human, "We should discuss the storage engine.")
    db.flush()
    question = ask_question(
        db,
        room,
        meta,
        "Which storage engine?",
        source_message_id=message.id,
    )
    assert question.source_message_id == message.id
    snapshot = services.build_snapshot(db, room.task)
    found = snapshot["human_attention"][0]
    assert found["source_message_id"] == message.id


def test_stale_answer_is_rejected_but_question_survives(db, room):
    meta = actor_for(room, "meta")
    human = actor_for(room, "human")
    question = ask_question(db, room, meta, "Which branch?")
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.answer_question(db, human, question, "main", expected_version=question.version + 5)
    assert caught.value.code == "stale_version"
    db.rollback()
    fresh = db.get(services.Question, question.id)
    assert fresh is not None
    assert fresh.status == "open"
