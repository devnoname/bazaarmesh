"""Room lifecycle, exclusive built-in roles, and explicit presence."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from bazaar_mesh import services
from bazaar_mesh.errors import Conflict, Forbidden, ValidationProblem
from bazaar_mesh.models import Event, Message, Participant
from bazaar_mesh.schemas import CreateRoom
from tests.conftest import actor_for, join_external


def test_creating_a_room_builds_permanent_participants(db, app_settings, room):
    people = db.scalars(
        select(Participant).where(Participant.task_id == room.task.id).order_by(Participant.id)
    ).all()
    assert [p.role for p in people] == ["human", "meta", "coder", "upstart", "police", "renegade", "grey_cardinal"]
    assert [p.type for p in people] == ["human", "builtin", "builtin", "builtin", "builtin", "builtin", "builtin"]
    assert people[3].token_hash is None
    assert all(p.presence == "active" for p in people)

    configs = services.list_agent_configs(db, room.task.id)
    assert {c.role for c in configs} == {"meta", "coder", "police", "renegade", "grey_cardinal", "oracle"}
    assert all(c.enabled for c in configs)

    snapshot = services.build_snapshot(db, room.task, history=20)
    assert snapshot["task"]["id"] == room.task.id
    assert snapshot["participants"][0]["role"] == "human"
    assert snapshot["noise"][0]["kind"] == "system"
    assert snapshot["task"]["latest_seq"] == 2
    upstart = people[3]
    messages = db.scalars(select(Message).where(Message.task_id == room.task.id, Message.participant_id == upstart.id)).all()
    assert len(messages) == 1
    assert messages[0].kind == "chat" and messages[0].body
    events = db.scalars(select(Event).where(Event.task_id == room.task.id).order_by(Event.seq)).all()
    assert [(event.seq, event.type) for event in events] == [(1, "room.created"), (2, "message.created")]
    assert events[1].actor_id == upstart.id
    assert str(events[1].entity_id) == str(messages[0].id)


@pytest.mark.parametrize("presence", ["absent", "left", "kicked"])
def test_upstart_presence_is_permanent(db, room, presence):
    upstart = db.scalar(select(Participant).where(Participant.task_id == room.task.id, Participant.role == "upstart"))
    with pytest.raises(Forbidden):
        services.set_presence(db, actor_for(room, "human"), upstart, presence)
    assert upstart.presence == "active"


def test_duplicate_repository_room_is_rejected(db, app_settings, tmp_path):
    repository = tmp_path / "repo"
    repository.mkdir()
    first = CreateRoom(title="First", repo_url="https://example.com/acme/project")
    services.create_room(db, app_settings, first)
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.create_room(
            db,
            app_settings,
            CreateRoom(title="Second", repo_url="https://example.com/acme/project"),
        )
    assert caught.value.code == "repository_already_has_room"


def test_missing_local_repository_is_rejected(app_settings, db, tmp_path):
    with pytest.raises(ValidationProblem):
        services.create_room(
            db,
            app_settings,
            CreateRoom(title="Missing repo", repo_path=str(tmp_path / "not-there")),
        )


def test_owner_key_opens_one_live_browser_session(db, room):
    first_human, first_token = services.open_human_session(db, room.task, room.owner_key)
    second_human, second_token = services.open_human_session(db, room.task, room.owner_key)
    db.commit()
    assert first_human.id == second_human.id
    assert first_token != second_token
    sessions = list(
        db.scalars(select(services.BrowserSession).where(services.BrowserSession.task_id == room.task.id)).all()
    )
    assert sum(1 for s in sessions if s.revoked_at is None) == 1
    assert services.session_by_token(db, second_token) is not None
    assert services.session_by_token(db, first_token) is None

    with pytest.raises(Forbidden):
        services.open_human_session(db, room.task, "not-the-owner-key")


def test_external_join_allows_only_ordinary_roles(db, room):
    reviewer, token = join_external(db, room, name="  reviewer   one ", role="reviewer")
    assert reviewer.name == "reviewer one"
    assert reviewer.type == "external"
    assert reviewer.capabilities == ["review"]
    assert token
    assert services.participant_by_token(db, token) is not None

    for display_role in ("meta", "coder", "human", "owner", "upstart"):
        participant, _ = services.join_room(
            db, room.task, task_key=room.task_key, name="cosmetic-role", role=display_role,
        )
        assert participant.type == "external"
        assert participant.role == "external"
        assert participant.display_role == display_role


def test_join_requires_the_task_key(db, room):
    with pytest.raises(Forbidden):
        services.join_room(
            db,
            room.task,
            task_key="wrong",
            name="intruder",
            role="reviewer",
        )


def test_presence_never_expires_and_only_heartbeat_refreshes_it(db, room):
    reviewer, _ = join_external(db, room)
    stale = datetime.now(UTC) - timedelta(days=365)
    # SQLite stores naive timestamps; compare on the same awareness.
    stale_naive = stale.replace(tzinfo=None)
    reviewer.last_seen = stale
    db.commit()

    services.heartbeat(db, reviewer)
    db.commit()
    db.refresh(reviewer)
    assert reviewer.presence == "active"
    assert reviewer.last_seen is not None
    assert reviewer.last_seen > stale_naive

    reviewer.presence = "absent"
    db.commit()
    old_seen = reviewer.last_seen
    services.heartbeat(db, reviewer)
    db.commit()
    db.refresh(reviewer)
    assert reviewer.presence == "absent"
    assert reviewer.last_seen == old_seen


def test_human_controls_meta_presence(db, room):
    human = actor_for(room, "human")
    meta = room.meta
    services.set_presence(db, human, meta, "absent")
    db.commit()
    db.refresh(meta)
    assert meta.presence == "absent"
    assert services.meta_present(db, room.task.id) is False

    services.set_presence(db, human, meta, "active")
    db.commit()
    assert services.meta_present(db, room.task.id) is True


def test_built_in_agents_cannot_be_kicked(db, room):
    human = actor_for(room, "human")
    with pytest.raises(Forbidden):
        services.set_presence(db, human, room.coder, "kicked")


def test_human_cannot_leave_but_external_agents_can(db, room):
    with pytest.raises(Forbidden):
        services.leave_room(db, actor_for(room, "human"))

    reviewer, _ = join_external(db, room)
    external = services.Actor(participant=reviewer, task=room.task)
    services.leave_room(db, external)
    db.commit()
    db.refresh(reviewer)
    assert reviewer.presence == "left"
    with pytest.raises(Forbidden):
        services.say(db, external, "I should not be able to speak now")


def test_close_and_reopen_are_human_owned(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")

    services.close_room(db, meta)
    db.commit()
    assert room.task.state == "closed"
    with pytest.raises(Forbidden):
        services.say(db, actor_for(room, "coder"), "work after close")

    with pytest.raises(Forbidden):
        services.reopen_room(db, meta)

    services.reopen_room(db, human)
    db.commit()
    assert room.task.state == "open"
    services.say(db, actor_for(room, "coder"), "work after reopen")
