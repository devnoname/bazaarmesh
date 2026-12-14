"""Ideas, disputes, decisions, stop requests, settings, and room control."""

from __future__ import annotations

import pytest

from bazaar_mesh import services
from bazaar_mesh.errors import Conflict, Forbidden
from tests.conftest import actor_for, join_external


def test_idea_lifecycle_preserves_human_cancellation(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    coder = actor_for(room, "coder")
    idea = services.propose_idea(db, coder, title="Add a queue", body="For retries.", priority=4)
    db.commit()
    assert idea.priority == 4

    boosted = services.boost_idea(db, meta, idea)
    db.commit()
    assert boosted.priority == 5

    completed = services.complete_idea(db, coder, boosted)
    db.commit()
    assert completed.status == "done"

    second = services.propose_idea(db, coder, title="Remove the queue", priority=1)
    db.commit()
    cancelled = services.cancel_idea(db, human, second)
    db.commit()
    assert cancelled.status == "cancelled"
    with pytest.raises(Forbidden):
        services.restore_idea(db, meta, cancelled)
    restored = services.restore_idea(db, human, cancelled)
    db.commit()
    assert restored.status == "open"


def test_idea_priority_cap_is_enforced(db, room):
    coder = actor_for(room, "coder")
    meta = actor_for(room, "meta")
    room.task.priority_cap = 1
    idea = services.propose_idea(db, coder, title="Capped", priority=1)
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.boost_idea(db, meta, idea)
    assert caught.value.code == "priority_cap"


def test_dispute_escalation_and_verdict(db, room):
    reviewer, _ = join_external(db, room, name="disputing-bot")
    external = services.Actor(participant=reviewer, task=room.task)
    dispute = services.open_dispute(db, external, subject="Two adapters", body="Which one?")
    db.commit()
    with pytest.raises(Forbidden):
        services.issue_verdict(db, external, dispute, "External verdict")
    escalated = services.escalate_dispute(db, actor_for(room, "meta"), dispute)
    db.commit()
    assert escalated.status == "escalated"
    resolved = services.issue_verdict(
        db, actor_for(room, "human"), escalated, "Keep the existing adapter."
    )
    db.commit()
    assert resolved.status == "resolved"
    assert resolved.verdict == "Keep the existing adapter."
    snapshot = services.build_snapshot(db, room.task)
    assert snapshot["open_disputes"] == []
    assert any(message["kind"] == "dispute" for message in snapshot["noise"])


def test_decisions_are_recorded_and_revoked(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    reviewer, _ = join_external(db, room)
    decision = services.make_decision(db, human, "Ship SQLite first.")
    db.commit()
    assert decision.kind == "human"
    with pytest.raises(Forbidden):
        services.make_decision(db, services.Actor(participant=reviewer, task=room.task), "External")
    with pytest.raises(Forbidden):
        services.revoke_decision(db, services.Actor(participant=reviewer, task=room.task), decision)
    with pytest.raises(Forbidden):
        services.revoke_decision(db, meta, decision)

    coordinated = services.make_decision(db, meta, "Keep the working PR small.")
    db.commit()
    services.revoke_decision(db, meta, coordinated)
    db.commit()
    assert coordinated.active is False

    services.revoke_decision(db, human, decision)
    db.commit()
    assert decision.active is False
    snapshot = services.build_snapshot(db, room.task)
    assert all(d["id"] != decision.id for d in snapshot["active_decisions"])


def test_stop_requests_pause_only_when_resolved(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    reviewer, _ = join_external(db, room)
    with pytest.raises(Forbidden):
        services.request_stop(db, services.Actor(participant=reviewer, task=room.task), "External")
    stop = services.request_stop(db, meta, "The oracle should decide.")
    db.commit()
    assert stop.kind == "stop_request"
    snapshot = services.build_snapshot(db, room.task)
    assert [s["id"] for s in snapshot["stop_requests"]] == [stop.id]

    duplicate = services.request_stop(db, human, "Already requested.")
    db.commit()
    assert duplicate.id == stop.id

    resolved = services.resolve_stop(db, human, stop)
    db.commit()
    assert resolved.active is False
    assert services.build_snapshot(db, room.task)["stop_requests"] == []


def test_settings_and_working_pr_are_human_owned(db, room):
    human = actor_for(room, "human")
    coder = actor_for(room, "coder")
    meta = actor_for(room, "meta")
    with pytest.raises(Forbidden):
        services.update_settings(
            db, meta, values={"title": "Meta title"}
        )
    updated = services.update_settings(
        db,
        human,
        values={"title": "Human title", "oracle_budget_usd": 12.5},
    )
    db.commit()
    assert updated.title == "Human title"
    assert updated.oracle_budget_usd == 12.5

    with pytest.raises(Forbidden):
        services.set_working_pr(
            db, meta, url="https://example.com/pr/1"
        )
    pr = services.set_working_pr(
        db, coder, url="https://example.com/pr/1", number=1
    )
    db.commit()
    assert pr.working_pr_url == "https://example.com/pr/1"
    assert pr.working_pr_number == 1


def test_pause_resume_and_reopen_flow(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    services.pause_room(db, meta)
    db.commit()
    assert room.task.state == "paused"
    services.resume_room(db, human)
    db.commit()
    assert room.task.state == "open"
    services.close_room(db, human)
    db.commit()
    assert room.task.state == "closed"
    with pytest.raises(Forbidden):
        services.say(db, actor_for(room, "coder"), "No work in a closed room")
    services.reopen_room(db, human)
    db.commit()
    assert room.task.state == "open"
