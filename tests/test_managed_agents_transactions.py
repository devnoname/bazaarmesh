import asyncio

import pytest
from sqlalchemy.orm import Session

from bazaar_mesh import agents_bridge, api
from bazaar_mesh.auth import hash_secret
from bazaar_mesh.db import get_engine
from bazaar_mesh.models import ManagedAgent, Participant
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import AgentLaunch


@pytest.fixture
def human_actor(monkeypatch, room):
    monkeypatch.setattr(api, "resolve_actor", lambda *args, **kwargs: Actor(participant=room.human, task=room.task))


def test_launch_commits_before_scheduling(db, room, human_actor, monkeypatch):
    def launch(managed_id, **args):
        with Session(get_engine()) as other:
            managed = other.get(ManagedAgent, managed_id)
            participant = other.get(Participant, args["participant_id"])
            assert managed.participant_id == participant.id
            assert participant.token_hash == hash_secret(args["token"])
            assert managed.status == "starting"

    monkeypatch.setattr(agents_bridge, "launch_managed", launch)
    result = api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)
    assert result["entity"]["status"] == "starting"


def test_launch_commit_failure_does_not_schedule(db, room, human_actor, monkeypatch):
    launched = []
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: launched.append(args))
    monkeypatch.setattr(db, "commit", lambda: (_ for _ in ()).throw(RuntimeError("commit failed")))
    with pytest.raises(RuntimeError, match="commit failed"):
        api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)
    assert not launched


def test_restart_commits_before_scheduling_and_closes_transaction_for_stop(db, room, human_actor, monkeypatch):
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: None)
    result = api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)
    managed_id = result["entity"]["id"]

    async def stop(_):
        assert not db.in_transaction()
        with Session(get_engine()) as other:
            other.get(ManagedAgent, managed_id).status = "stopped"
            other.commit()

    def launch(agent_id, **args):
        with Session(get_engine()) as other:
            assert other.get(ManagedAgent, agent_id).status == "starting"
            assert other.get(Participant, args["participant_id"]).token_hash == hash_secret(args["token"])

    monkeypatch.setattr(agents_bridge, "stop_managed", stop)
    monkeypatch.setattr(agents_bridge, "launch_managed", launch)
    asyncio.run(api.managed_agent_restart_endpoint(room.task.id, managed_id, None, db))


def test_restart_failed_commit_does_not_schedule(db, room, human_actor, monkeypatch):
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: None)
    result = api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)
    launched = []
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: launched.append(args))
    commit = db.commit
    calls = 0

    def fail_second_commit():
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("commit failed")
        commit()

    async def stop(_):
        assert not db.in_transaction()

    monkeypatch.setattr(db, "commit", fail_second_commit)
    monkeypatch.setattr(agents_bridge, "stop_managed", stop)
    with pytest.raises(RuntimeError, match="commit failed"):
        asyncio.run(api.managed_agent_restart_endpoint(room.task.id, result["entity"]["id"], None, db))
    assert not launched


def test_stop_closes_transaction_before_runtime_stop(db, room, human_actor, monkeypatch):
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: None)
    result = api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)

    async def stop(_):
        assert not db.in_transaction()

    monkeypatch.setattr(agents_bridge, "stop_managed", stop)
    asyncio.run(api.managed_agent_stop_endpoint(room.task.id, result["entity"]["id"], None, db))
