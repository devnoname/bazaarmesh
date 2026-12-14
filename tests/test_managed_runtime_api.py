"""Tests for GET /rooms/{id}/runtime and PUT /rooms/{id}/managed-agents/{managed_id}."""
from __future__ import annotations

import pytest
from sqlalchemy.orm import Session

from bazaar_mesh import agents_bridge, api
from bazaar_mesh.models import AgentConfig, ManagedAgent, Participant
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import AgentLaunch, ManagedAgentUpdate


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _human_actor(room):
    return Actor(participant=room.human, task=room.task)


def _meta_actor(room):
    return Actor(participant=room.meta, task=room.task)


def _launch_managed(db: Session, room, monkeypatch) -> int:
    """Patch resolve_actor as human, patch launch_managed as no-op, then launch."""
    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *a, **kw: None)
    result = api.managed_agent_launch_endpoint(
        room.task.id,
        AgentLaunch(name="test-bot", prompt="do work", role="reviewer"),
        None,  # request not used after monkeypatching resolve_actor
        db,
    )
    return result["entity"]["id"]


# ---------------------------------------------------------------------------
# GET /rooms/{task_id}/runtime — managed agent path
# ---------------------------------------------------------------------------


def test_runtime_get_managed_defaults(db, room, monkeypatch):
    """Freshly launched managed agent returns paused=False, interval=None."""
    managed_id = _launch_managed(db, room, monkeypatch)
    managed = db.get(ManagedAgent, managed_id)
    participant = db.get(Participant, managed.participant_id)

    monkeypatch.setattr(
        api, "resolve_actor",
        lambda *a, **kw: Actor(participant=participant, task=room.task),
    )
    result = api.runtime_state_endpoint(room.task.id, None, db)
    rt = result["runtime"]
    assert rt["paused"] is False
    assert rt["interval_seconds"] is None


def test_runtime_get_managed_reflects_update(db, room, monkeypatch):
    """After a PUT the runtime endpoint returns updated values."""
    managed_id = _launch_managed(db, room, monkeypatch)
    managed = db.get(ManagedAgent, managed_id)
    participant = db.get(Participant, managed.participant_id)

    # Human updates the managed agent
    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    api.managed_agent_update_endpoint(
        room.task.id,
        managed_id,
        ManagedAgentUpdate(runtime_paused=True, runtime_interval_seconds=42.0),
        None,
        db,
    )

    # Read back as the managed participant
    monkeypatch.setattr(
        api, "resolve_actor",
        lambda *a, **kw: Actor(participant=participant, task=room.task),
    )
    result = api.runtime_state_endpoint(room.task.id, None, db)
    rt = result["runtime"]
    assert rt["paused"] is True
    assert rt["interval_seconds"] == 42.0


# ---------------------------------------------------------------------------
# GET /rooms/{task_id}/runtime — built-in agent path
# ---------------------------------------------------------------------------


def test_runtime_get_builtin_meta(db, room, monkeypatch):
    """Built-in meta agent falls back to its AgentConfig."""
    config = db.query(AgentConfig).filter_by(task_id=room.task.id, role="meta").first()
    assert config is not None
    config.runtime_paused = True
    config.runtime_interval_seconds = 15.0
    db.commit()

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _meta_actor(room))
    result = api.runtime_state_endpoint(room.task.id, None, db)
    rt = result["runtime"]
    assert rt["paused"] is True
    assert rt["interval_seconds"] == 15.0


def test_runtime_get_builtin_meta_defaults(db, room, monkeypatch):
    """Built-in meta with default config returns paused=False, interval=None."""
    config = db.query(AgentConfig).filter_by(task_id=room.task.id, role="meta").first()
    if config:
        config.runtime_paused = False
        config.runtime_interval_seconds = None
        db.commit()

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _meta_actor(room))
    result = api.runtime_state_endpoint(room.task.id, None, db)
    rt = result["runtime"]
    assert rt["paused"] is False
    assert rt["interval_seconds"] is None


# ---------------------------------------------------------------------------
# PUT /rooms/{task_id}/managed-agents/{managed_id}
# ---------------------------------------------------------------------------


def test_put_managed_pause(db, room, monkeypatch):
    """Human can pause a managed agent; version increments to 2."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    result = api.managed_agent_update_endpoint(
        room.task.id,
        managed_id,
        ManagedAgentUpdate(runtime_paused=True),
        None,
        db,
    )
    entity = result["entity"]
    assert entity["runtime_paused"] is True
    assert entity["version"] == 2


def test_put_managed_interval(db, room, monkeypatch):
    """Human can set the interval on a managed agent."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    result = api.managed_agent_update_endpoint(
        room.task.id,
        managed_id,
        ManagedAgentUpdate(runtime_interval_seconds=30.0),
        None,
        db,
    )
    assert result["entity"]["runtime_interval_seconds"] == 30.0


def test_put_managed_clear_interval(db, room, monkeypatch):
    """Human can clear the interval by passing null."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_interval_seconds=10.0), None, db,
    )
    result = api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_interval_seconds=None), None, db,
    )
    assert result["entity"]["runtime_interval_seconds"] is None


def test_put_managed_version_conflict(db, room, monkeypatch):
    """Stale expected_version raises Conflict."""
    from bazaar_mesh.errors import Conflict

    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    with pytest.raises(Conflict):
        api.managed_agent_update_endpoint(
            room.task.id,
            managed_id,
            ManagedAgentUpdate(runtime_paused=True, expected_version=999),
            None,
            db,
        )


def test_put_managed_forbidden_for_agent(db, room, monkeypatch):
    """Non-human participant cannot call PUT managed-agents."""
    from bazaar_mesh.errors import Forbidden

    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _meta_actor(room))
    with pytest.raises(Forbidden):
        api.managed_agent_update_endpoint(
            room.task.id,
            managed_id,
            ManagedAgentUpdate(runtime_paused=True),
            None,
            db,
        )


def test_put_managed_wrong_room(db, room, monkeypatch):
    """PUT rejects a managed agent that belongs to a different room."""
    from bazaar_mesh.errors import NotFound

    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    with pytest.raises(NotFound):
        api.managed_agent_update_endpoint(
            "other-room-id",
            managed_id,
            ManagedAgentUpdate(runtime_paused=True),
            None,
            db,
        )


def test_put_managed_version_increments_per_call(db, room, monkeypatch):
    """Each PUT call increments the version by exactly one."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human_actor(room))
    r1 = api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=True), None, db,
    )
    r2 = api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=False), None, db,
    )
    assert r2["entity"]["version"] == r1["entity"]["version"] + 1
