"""The explicit authority matrix is the single source of truth for permissions."""

from __future__ import annotations

import pytest

from bazaar_mesh import permissions
from bazaar_mesh.models import Participant, Question
from tests.conftest import actor_for, join_external


def test_human_is_supreme_on_administrative_actions(room):
    human = actor_for(room, "human")
    administrative = [
        permissions.CLOSE_ROOM,
        permissions.REOPEN_ROOM,
        permissions.PAUSE_ROOM,
        permissions.RESUME_ROOM,
        permissions.CONFIGURE_AGENTS,
        permissions.STOP_AND_ASK_ORACLE,
        permissions.RESOLVE_ORACLE,
        permissions.MANAGE_AGENTS,
        permissions.SETTINGS,
        permissions.MANAGE_META,
        permissions.MAKE_DECISION,
        permissions.REVOKE_DECISION,
        permissions.RESOLVE_STOP,
        permissions.SET_WORKING_PR,
    ]
    for action in administrative:
        ok, reason = permissions.allowed(human, action)
        assert ok, f"human should be allowed to {action}: {reason}"


def test_external_agents_cannot_govern_the_room(db, room):
    reviewer, _ = join_external(db, room)
    external = permissions.Actor(participant=reviewer, task=room.task)
    denied = [
        permissions.SETTINGS,
        permissions.CONFIGURE_AGENTS,
        permissions.STOP_AND_ASK_ORACLE,
        permissions.MANAGE_AGENTS,
        permissions.MANAGE_META,
        permissions.MAKE_DECISION,
        permissions.REVOKE_DECISION,
        permissions.ISSUE_VERDICT,
        permissions.ESCALATE_DISPUTE,
        permissions.RESOLVE_STOP,
        permissions.PUBLISH_RELEASE,
        permissions.SET_WORKING_PR,
        permissions.CANCEL_IDEA,
        permissions.COMPLETE_IDEA,
        permissions.RESTORE_IDEA,
    ]
    for action in denied:
        ok, reason = permissions.allowed(external, action)
        assert not ok, f"external should not be allowed to {action}"
        assert reason


def test_meta_coordinates_but_does_not_own_the_room(room):
    meta = actor_for(room, "meta")
    allowed = [
        permissions.MAKE_DECISION,
        permissions.REVOKE_DECISION,
        permissions.ESCALATE_DISPUTE,
        permissions.ISSUE_VERDICT,
        permissions.RESOLVE_STOP,
        permissions.REQUEST_STOP,
        permissions.PAUSE_ROOM,
        permissions.CLOSE_ROOM,
    ]
    for action in allowed:
        ok, reason = permissions.allowed(meta, action)
        assert ok, f"meta should be allowed to {action}: {reason}"

    denied = [
        permissions.RESUME_ROOM,
        permissions.REOPEN_ROOM,
        permissions.CONFIGURE_AGENTS,
        permissions.STOP_AND_ASK_ORACLE,
        permissions.RESOLVE_ORACLE,
        permissions.MANAGE_AGENTS,
        permissions.MANAGE_META,
        permissions.SETTINGS,
        permissions.PUBLISH_RELEASE,
        permissions.SET_WORKING_PR,
        permissions.LEAVE,
    ]
    for action in denied:
        ok, _ = permissions.allowed(meta, action)
        assert not ok, f"meta should not be allowed to {action}"


def test_coder_owns_code_and_releases_only(room):
    coder = actor_for(room, "coder")
    assert permissions.allowed(coder, permissions.PUBLISH_RELEASE)[0]
    assert permissions.allowed(coder, permissions.SET_WORKING_PR)[0]
    assert permissions.allowed(coder, permissions.COMPLETE_IDEA)[0]
    assert not permissions.allowed(coder, permissions.MAKE_DECISION)[0]
    assert not permissions.allowed(coder, permissions.SETTINGS)[0]
    assert not permissions.allowed(coder, permissions.CANCEL_IDEA)[0]


def test_question_answers_respect_the_addressee(room):
    coder = actor_for(room, "coder")
    meta = actor_for(room, "meta")
    human_question = Question(
        task_id=room.task.id, author_id=room.meta.id, target_type="human", status="open", seq=1
    )
    meta_question = Question(
        task_id=room.task.id, author_id=room.human.id, target_type="meta", status="open", seq=2
    )
    # A question addressed to the human is answered by the human only.
    assert not permissions.allowed(coder, permissions.ANSWER, question=human_question)[0]
    assert not permissions.allowed(meta, permissions.ANSWER, question=human_question)[0]
    assert permissions.allowed(actor_for(room, "human"), permissions.ANSWER, question=human_question)[0]
    # A question addressed to the meta is answered by the meta.
    assert permissions.allowed(meta, permissions.ANSWER, question=meta_question)[0]
    assert not permissions.allowed(coder, permissions.ANSWER, question=meta_question)[0]


def test_withdraw_is_author_or_human_only(db, room):
    reviewer, _ = join_external(db, room)
    other, _ = join_external(db, room, name="other-bot", role="critic")
    question = Question(
        task_id=room.task.id, author_id=reviewer.id, target_type="human", status="open", seq=1
    )
    reviewer_actor = permissions.Actor(participant=reviewer, task=room.task)
    other_actor = permissions.Actor(participant=other, task=room.task)
    assert permissions.allowed(reviewer_actor, permissions.WITHDRAW_QUESTION, question=question)[0]
    assert not permissions.allowed(other_actor, permissions.WITHDRAW_QUESTION, question=question)[0]
    assert permissions.allowed(actor_for(room, "human"), permissions.WITHDRAW_QUESTION, question=question)[0]


def test_meta_manages_ordinary_participants_only(db, room):
    reviewer, _ = join_external(db, room)
    meta = actor_for(room, "meta")
    coder_target = Participant(
        task_id=room.task.id, name="coder", role="coder", type="builtin", presence="active"
    )
    human_target = Participant(
        task_id=room.task.id, name="owner", role="human", type="human", presence="active"
    )
    assert permissions.allowed(meta, permissions.MANAGE_PARTICIPANT, target=reviewer)[0]
    assert not permissions.allowed(meta, permissions.MANAGE_PARTICIPANT, target=coder_target)[0]
    assert not permissions.allowed(meta, permissions.MANAGE_PARTICIPANT, target=human_target)[0]


def test_non_active_participant_is_denied_everything(db, room):
    reviewer, _ = join_external(db, room)
    reviewer.presence = "left"
    external = permissions.Actor(participant=reviewer, task=room.task)
    ok, reason = permissions.allowed(external, permissions.CHAT)
    assert not ok
    assert "not active" in reason


def test_only_the_author_or_human_can_delegate(room):
    question = Question(
        task_id=room.task.id, author_id=room.meta.id, target_type="human", status="open", seq=1
    )
    assert permissions.allowed(actor_for(room, "human"), permissions.DELEGATE_QUESTION, question=question)[0]
    assert not permissions.allowed(actor_for(room, "meta"), permissions.DELEGATE_QUESTION, question=question)[0]
    assert not permissions.allowed(actor_for(room, "coder"), permissions.DELEGATE_QUESTION, question=question)[0]
