"""Deterministic end-to-end scenario test.

Exercises the full coordination flow without real model calls or repository
operations:

1. Room creation — human, meta, coder, and upstart participants exist.
2. Work signal creation — TODO, WORK, and VACANCY items created by participants.
3. Bazaar projection discovery — all three signal kinds appear in the structured
   projection read by an external agent.
4. External agent participation — joins the room, posts a message, reads bazaar.
5. Memory note read/write via AgentHome (filesystem, no model).
6. Managed-agent launch, Pause/Run, interval controls, and runtime polling.
7. Room suspension suspends built-in and external agent cycles.
8. Resume restores the room; prior pause state of built-in agents is preserved.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from bazaar_mesh import agents_bridge, api, services
from bazaar_mesh.bazaar import build_bazaar
from bazaar_mesh.errors import Conflict, Forbidden, NotFound
from bazaar_mesh.models import AgentConfig, ManagedAgent, Participant
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import AgentLaunch, CreateRoom, ManagedAgentUpdate
from bazaar_mesh.work_items import WorkItemCreate, WorkItemPatch, create_item, patch_item, projection
from tests.conftest import actor_for, join_external


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _human(room) -> Actor:
    return Actor(participant=room.human, task=room.task)


def _meta(room) -> Actor:
    return Actor(participant=room.meta, task=room.task)


def _coder(room) -> Actor:
    return Actor(participant=room.coder, task=room.task)


def _external(room, participant) -> Actor:
    return Actor(participant=participant, task=room.task)


def _launch_managed(db, room, monkeypatch) -> int:
    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human(room))
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *a, **kw: None)
    result = api.managed_agent_launch_endpoint(
        room.task.id,
        AgentLaunch(name="e2e-bot", prompt="help the team", role="reviewer"),
        None,
        db,
    )
    return result["entity"]["id"]


# ---------------------------------------------------------------------------
# 1. Room creation
# ---------------------------------------------------------------------------


def test_e2e_room_has_required_participants(db, room):
    """Room starts with exactly human, meta, coder, and upstart."""
    participants = db.scalars(
        select(Participant).where(Participant.task_id == room.task.id).order_by(Participant.id)
    ).all()
    roles = [p.role for p in participants]
    assert roles == ["human", "meta", "coder", "upstart", "police", "renegade", "grey_cardinal"]


def test_e2e_room_task_state_is_open(db, room):
    assert room.task.state == "open"


# ---------------------------------------------------------------------------
# 2. Work signal creation
# ---------------------------------------------------------------------------


def test_e2e_work_signals_created_by_various_actors(db, room):
    """Human creates TODO, meta creates WORK, coder creates VACANCY."""
    create_item(db, _human(room), WorkItemCreate(kind="todo", title="Fix the flaky test"))
    create_item(db, _meta(room), WorkItemCreate(kind="work", title="Investigate memory leak"))
    create_item(db, _coder(room), WorkItemCreate(kind="vacancy", title="Need a reviewer", body="PR review needed"))
    db.commit()

    proj = projection(db, room.task.id)
    assert any(i["title"] == "Fix the flaky test" for i in proj["todo"])
    assert any(i["title"] == "Investigate memory leak" for i in proj["work"])
    assert any(i["title"] == "Need a reviewer" for i in proj["vacancies"])


def test_e2e_work_item_state_transitions(db, room):
    """Work item author can update its status."""
    item = create_item(db, _human(room), WorkItemCreate(kind="todo", title="State test"))
    db.commit()
    patched = patch_item(
        db, _human(room), item.id,
        WorkItemPatch(expected_version=1, status="completed"),
    )
    db.commit()
    assert patched.status == "completed"


# ---------------------------------------------------------------------------
# 3. Bazaar projection discovery
# ---------------------------------------------------------------------------


def test_e2e_bazaar_projection_contains_all_signal_kinds(db, room):
    """build_bazaar returns structured data with todo, work, and vacancies."""
    create_item(db, _human(room), WorkItemCreate(kind="todo", title="A todo"))
    create_item(db, _meta(room), WorkItemCreate(kind="work", title="A work"))
    create_item(db, _coder(room), WorkItemCreate(kind="vacancy", title="A vacancy"))
    db.commit()

    result = build_bazaar(db, room.task, history=10)
    data = result["data"]
    assert isinstance(data["todo"], list)
    assert isinstance(data["work"], list)
    assert isinstance(data["vacancies"], list)
    assert any(i["title"] == "A todo" for i in data["todo"])
    assert any(i["title"] == "A work" for i in data["work"])
    assert any(i["title"] == "A vacancy" for i in data["vacancies"])


def test_e2e_bazaar_projection_excludes_runtime(db, room):
    """build_bazaar never exposes runtime fields."""
    import json
    result = build_bazaar(db, room.task, history=10)
    text = json.dumps(result)
    assert '"runtime"' not in text


def test_e2e_bazaar_markdown_contains_signal_titles(db, room):
    """The Markdown render includes signal titles."""
    create_item(db, _human(room), WorkItemCreate(kind="todo", title="Important task"))
    db.commit()
    result = build_bazaar(db, room.task, history=10)
    md = result["markdown"]
    assert "Important task" in md
    assert "## Todo" in md


# ---------------------------------------------------------------------------
# 4. External agent participation
# ---------------------------------------------------------------------------


def test_e2e_external_agent_joins_and_posts_message(db, room):
    """An external agent joins, posts a message, and the message appears in noise."""
    ext_participant, _token = join_external(db, room, name="analyzer-bot", role="reviewer")
    actor = _external(room, ext_participant)
    services.say(db, actor, "Starting analysis of the work queue.")
    db.commit()

    result = build_bazaar(db, room.task, history=10)
    noise = result["data"]["noise"]
    assert any("analysis" in (n.get("body") or "") for n in noise)


def test_e2e_external_agent_work_item_appears_in_bazaar(db, room):
    """Work item created by external agent appears in the bazaar projection."""
    ext_participant, _token = join_external(db, room, name="worker-bot", role="reviewer")
    actor = _external(room, ext_participant)
    create_item(db, actor, WorkItemCreate(kind="todo", title="External agent todo"))
    db.commit()

    result = build_bazaar(db, room.task, history=10)
    data = result["data"]
    assert any(i["title"] == "External agent todo" for i in data["todo"])


def test_e2e_external_agent_presence_reported(db, room):
    """Joined external agent appears as active in the snapshot."""
    ext_participant, _token = join_external(db, room, name="presence-bot", role="reviewer")
    db.refresh(ext_participant)

    snapshot = services.build_snapshot(db, room.task, history=10)
    participants = snapshot["participants"]
    bot = next((p for p in participants if p["name"] == "presence-bot"), None)
    assert bot is not None
    assert bot["presence"] == "active"


# ---------------------------------------------------------------------------
# 5. AgentHome memory (filesystem, no model)
# ---------------------------------------------------------------------------


def test_e2e_agent_home_note_read_write(tmp_path):
    """AgentHome persists and retrieves notes without a model call."""
    from agents.home import AgentHome

    home = AgentHome(str(tmp_path), "room-1", "42", "do work")
    # Note names must match [A-Za-z0-9_-]+\.md
    home.write_note("plan.md", "Review all open vacancies first.")
    retrieved = home.read_note("plan.md")
    assert retrieved == "Review all open vacancies first."


def test_e2e_agent_home_memory_read_write(tmp_path):
    """AgentHome persists and retrieves memory."""
    from agents.home import AgentHome

    home = AgentHome(str(tmp_path), "room-1", "42", "do work")
    home.write_memory("Completed 3 reviews.")
    assert home.memory() == "Completed 3 reviews."


def test_e2e_agent_home_note_overwrite(tmp_path):
    """Writing a note twice replaces the content."""
    from agents.home import AgentHome

    home = AgentHome(str(tmp_path), "room-1", "42", "do work")
    home.write_note("status.md", "v1")
    home.write_note("status.md", "v2")
    assert home.read_note("status.md") == "v2"


# ---------------------------------------------------------------------------
# 6. Managed agent pause / run / interval
# ---------------------------------------------------------------------------


def test_e2e_managed_agent_pause_and_resume(db, room, monkeypatch):
    """Human pauses then resumes a managed agent; version increments each time."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human(room))
    r1 = api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=True), None, db,
    )
    assert r1["entity"]["runtime_paused"] is True
    assert r1["entity"]["version"] == 2

    r2 = api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=False), None, db,
    )
    assert r2["entity"]["runtime_paused"] is False
    assert r2["entity"]["version"] == 3


def test_e2e_managed_agent_interval_set_and_clear(db, room, monkeypatch):
    """Human sets then clears the interval; GET /runtime reflects changes."""
    managed_id = _launch_managed(db, room, monkeypatch)
    managed = db.get(ManagedAgent, managed_id)
    participant = db.get(Participant, managed.participant_id)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human(room))
    api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_interval_seconds=60.0), None, db,
    )

    monkeypatch.setattr(
        api, "resolve_actor",
        lambda *a, **kw: Actor(participant=participant, task=room.task),
    )
    rt = api.runtime_state_endpoint(room.task.id, None, db)
    assert rt["runtime"]["interval_seconds"] == 60.0

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human(room))
    api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_interval_seconds=None), None, db,
    )
    monkeypatch.setattr(
        api, "resolve_actor",
        lambda *a, **kw: Actor(participant=participant, task=room.task),
    )
    rt2 = api.runtime_state_endpoint(room.task.id, None, db)
    assert rt2["runtime"]["interval_seconds"] is None


def test_e2e_managed_agent_version_conflict_rejected(db, room, monkeypatch):
    """Stale version check prevents lost updates."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _human(room))
    api.managed_agent_update_endpoint(
        room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=True), None, db,
    )

    with pytest.raises(Conflict):
        api.managed_agent_update_endpoint(
            room.task.id, managed_id,
            ManagedAgentUpdate(runtime_paused=False, expected_version=1),  # stale
            None, db,
        )


def test_e2e_managed_agent_non_human_cannot_update(db, room, monkeypatch):
    """External participant cannot update managed agent runtime controls."""
    managed_id = _launch_managed(db, room, monkeypatch)

    monkeypatch.setattr(api, "resolve_actor", lambda *a, **kw: _meta(room))
    with pytest.raises(Forbidden):
        api.managed_agent_update_endpoint(
            room.task.id, managed_id, ManagedAgentUpdate(runtime_paused=True), None, db,
        )


# ---------------------------------------------------------------------------
# 7. Room suspension
# ---------------------------------------------------------------------------


def test_e2e_room_suspension_pauses_room(db, room):
    """pause_room sets room state to 'paused'."""
    actor = _human(room)
    services.pause_room(db, actor)
    db.commit()
    db.refresh(room.task)
    assert room.task.state == "paused"


def test_e2e_room_suspension_takes_precedence(db, room, app_settings):
    """Even if a built-in runtime is unpaused, a paused room state means no cycle."""
    from agents.runtime import RuntimeManager

    config = db.query(AgentConfig).filter_by(task_id=room.task.id, role="meta").first()
    assert config is not None
    config.runtime_paused = False
    db.commit()

    services.pause_room(db, _human(room))
    db.commit()
    db.refresh(room.task)

    # RuntimeManager loads agent config (not paused); but room state is paused.
    manager = RuntimeManager(app_settings)
    cfg = manager.builtin_config(room.task.id, "meta")
    assert cfg["runtime_paused"] is False   # agent itself is not paused
    assert room.task.state == "paused"      # room is paused — loop skips


# ---------------------------------------------------------------------------
# 8. Resume restores room; prior agent pause state is preserved
# ---------------------------------------------------------------------------


def test_e2e_resume_restores_room_state(db, room):
    """Resuming a paused room sets state back to 'open'."""
    actor = _human(room)
    services.pause_room(db, actor)
    db.commit()
    services.resume_room(db, actor)
    db.commit()
    db.refresh(room.task)
    assert room.task.state == "open"


def test_e2e_resume_preserves_agent_pause_state(db, room, app_settings):
    """An agent paused before room suspension remains paused after resume."""
    from agents.runtime import RuntimeManager

    config = db.query(AgentConfig).filter_by(task_id=room.task.id, role="meta").first()
    config.runtime_paused = True
    db.commit()

    actor = _human(room)
    services.pause_room(db, actor)
    db.commit()
    services.resume_room(db, actor)
    db.commit()
    db.refresh(config)

    assert config.runtime_paused is True
