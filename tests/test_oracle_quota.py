"""Concurrency and pre-submission reservation behavior."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy.orm import Session

from bazaar_mesh import services
from bazaar_mesh.db import get_engine
from bazaar_mesh.errors import Conflict
from bazaar_mesh.models import Participant, Task
from bazaar_mesh.permissions import Actor


def test_concurrent_reservations_are_serialized(db, room, app_settings):
    task_id, actor_id = room.task.id, room.meta.id
    barrier = Barrier(2)

    def attempt():
        with Session(get_engine(), expire_on_commit=False) as session:
            actor = Actor(task=session.get(Task, task_id), participant=session.get(Participant, actor_id))
            barrier.wait()
            try:
                services.create_oracle_call(session, app_settings, actor, question="Advice?", mode="ordinary")
                session.commit()
                return "created"
            except Conflict as exc:
                session.rollback()
                return exc.code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert sorted(results) == ["created", "oracle_quota_exhausted"]


def test_human_calls_neither_reserve_nor_consume_agent_quota(db, room, app_settings):
    from tests.conftest import actor_for

    human = actor_for(room, "human")
    agent = actor_for(room, "meta")
    services.create_oracle_call(db, app_settings, human, question="First", mode="ordinary")
    services.create_oracle_call(db, app_settings, human, question="Second", mode="ordinary")
    db.commit()
    assert services.build_snapshot(db, room.task)["oracle"]["quota_available"]
    services.create_oracle_call(db, app_settings, agent, question="Agent", mode="ordinary")
    db.commit()
    assert not services.build_snapshot(db, room.task)["oracle"]["quota_available"]
    services.create_oracle_call(db, app_settings, human, question="Third", mode="ordinary")
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.create_oracle_call(db, app_settings, agent, question="Again", mode="ordinary")
    assert caught.value.code == "oracle_quota_exhausted"


def test_local_configuration_failure_releases_reservation(db, room, app_settings, monkeypatch):
    import asyncio
    import agents.oracle as oracle
    from agents.model import ModelConfigurationError
    from tests.conftest import actor_for

    actor = actor_for(room, "meta")
    call, _ = services.create_oracle_call(db, app_settings, actor, question="Advice?", mode="ordinary")
    db.commit()

    class Client:
        def __init__(self, **kwargs):
            pass

        async def chat(self, *args, **kwargs):
            raise ModelConfigurationError("missing key")

    monkeypatch.setattr(oracle, "ModelClient", Client)
    asyncio.run(oracle.run_oracle_call(call.id, app_settings))
    db.expire_all()
    assert db.get(type(call), call.id).quota_released
    services.create_oracle_call(db, app_settings, actor, question="Try again", mode="ordinary")
