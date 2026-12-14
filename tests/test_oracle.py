"""Oracle eligibility, room suspension, failure handling, and no automatic retries."""

from __future__ import annotations

import asyncio
import types

import pytest

from bazaar_mesh import services
from bazaar_mesh.config import get_settings
from bazaar_mesh.errors import Conflict, Forbidden
from bazaar_mesh.models import OracleCall
from tests.conftest import actor_for, join_external


def oracle_config(db, room):
    return services.get_agent_config(db, room.task.id, "oracle")


def test_unconfigured_oracle_preserves_the_room(db, room):
    config = oracle_config(db, room)
    config.model = ""
    config.base_url = ""
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.create_oracle_call(
            db, get_settings(), actor_for(room, "human"), question="Hello?", mode="stop"
        )
    assert caught.value.code == "oracle_unconfigured"
    db.rollback()
    db.expire_all()
    task = services.get_task(db, room.task.id)
    assert task.state == "open"


def test_stop_and_ask_suspends_the_whole_room(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    coder = actor_for(room, "coder")

    with pytest.raises(Forbidden):
        services.create_oracle_call(
            db, get_settings(), meta, question="Should we?", mode="stop"
        )

    call, description = services.create_oracle_call(
        db,
        get_settings(),
        human,
        question="Should the storage engine change?",
        mode="stop",
    )
    db.commit()
    assert call.status == "pending"
    assert description
    assert room.task.state == "waiting_for_oracle"

    with pytest.raises(Conflict) as caught:
        services.say(db, coder, "I will keep working while the oracle thinks.")
    assert caught.value.code == "waiting_for_oracle"

    # The human can still speak into the suspended room.
    services.say(db, human, "Please consider the migration cost.")
    db.commit()

    with pytest.raises(Conflict) as caught:
        services.create_oracle_call(
            db, get_settings(), human, question="Another stop", mode="stop"
        )
    assert caught.value.code == "oracle_busy"


def test_completed_stop_consultation_resumes_work_and_records_cost(db, room):
    human = actor_for(room, "human")
    call, _ = services.create_oracle_call(
        db, get_settings(), human, question="Which path?", mode="stop"
    )
    db.commit()
    before = room.task.oracle_spent_usd
    services.complete_oracle_call(
        db,
        call.id,
        answer="Keep the existing adapter until the migration is proven.",
        input_tokens=1200,
        output_tokens=240,
        cost_usd=0.5,
    )
    db.commit()
    assert room.task.state == "open"
    assert room.task.oracle_spent_usd == pytest.approx(before + 0.5)
    snapshot = services.build_snapshot(db, room.task, history=20)
    assert snapshot["oracle"]["latest"]["status"] == "succeeded"
    assert "Keep the existing adapter" in snapshot["oracle"]["latest"]["answer"]
    assert any(message["kind"] == "oracle" for message in snapshot["noise"])


def test_failed_stop_consultation_waits_for_the_human(db, room):
    human = actor_for(room, "human")
    meta = actor_for(room, "meta")
    call, _ = services.create_oracle_call(
        db, get_settings(), human, question="Which path?", mode="stop"
    )
    db.commit()
    services.fail_oracle_call(db, call.id, "The billing outcome may be uncertain.")
    db.commit()
    assert room.task.state == "waiting_for_oracle"
    assert call.status == "failed"

    with pytest.raises(Forbidden):
        services.resume_after_failed_oracle(db, meta, call)

    services.resume_after_failed_oracle(db, human, call)
    db.commit()
    assert room.task.state == "open"
    snapshot = services.build_snapshot(db, room.task, history=20)
    assert any(event["type"] == "oracle.resumed" for event in services.list_events(db, room.task.id, 0))


def test_budget_does_not_block_human_calls(db, room):
    human = actor_for(room, "human")
    room.task.oracle_spent_usd = room.task.oracle_budget_usd
    db.commit()
    settings = get_settings()
    services.create_oracle_call(db, settings, human, question="First?", mode="ordinary")
    db.commit()
    services.create_oracle_call(db, settings, human, question="Another?", mode="stop")


def test_quota_expires_after_24_hours(db, room):
    from datetime import timedelta
    from bazaar_mesh.models import utcnow

    agent = actor_for(room, "meta")
    settings = get_settings()
    call, _ = services.create_oracle_call(db, settings, agent, question="First?", mode="ordinary")
    call.created_at = utcnow() - timedelta(hours=24, seconds=1)
    call.quota_at = call.created_at
    call.status = "succeeded"
    db.commit()
    services.create_oracle_call(db, settings, agent, question="Next?", mode="ordinary")


@pytest.mark.parametrize("presence", ["left", "kicked"])
def test_ordinary_oracle_does_not_treat_other_presence_as_absent(db, room, presence):
    room.meta.presence = presence
    db.flush()
    with pytest.raises(Forbidden):
        services.create_oracle_call(
            db, get_settings(), actor_for(room, "coder"), question="Advice?", mode="ordinary"
        )


def test_ordinary_oracle_requires_meta_or_meta_absence(db, room):
    coder = actor_for(room, "coder")
    with pytest.raises(Forbidden):
        services.create_oracle_call(
            db, get_settings(), coder, question="Advice?", mode="ordinary"
        )

    services.set_presence(db, actor_for(room, "human"), room.meta, "absent")
    db.commit()
    call, _ = services.create_oracle_call(
        db, get_settings(), coder, question="Advice?", mode="ordinary"
    )
    db.commit()
    assert call.mode == "ordinary"
    assert room.task.state == "open"


def test_oracle_runtime_failure_is_not_retried(db, room, monkeypatch):
    import agents.oracle as oracle_module

    human = actor_for(room, "human")
    call, _ = services.create_oracle_call(
        db, get_settings(), human, question="Which path?", mode="stop"
    )
    db.commit()

    attempts = {"count": 0}

    class FailingClient:
        def __init__(self, **kwargs):
            self.kwargs = kwargs

        async def chat(self, messages, tools=None):
            attempts["count"] += 1
            raise RuntimeError("network uncertainty")

    monkeypatch.setattr(oracle_module, "ModelClient", FailingClient)
    asyncio.run(oracle_module.run_oracle_call(call.id, get_settings()))

    db.expire_all()
    reloaded = db.get(OracleCall, call.id)
    assert reloaded.status == "failed"
    assert "no automatic retry" in (reloaded.error or "").lower()
    assert room.task.state == "waiting_for_oracle"

    # Running the worker again must do nothing: the call is no longer pending.
    asyncio.run(oracle_module.run_oracle_call(call.id, get_settings()))
    assert attempts["count"] == 1
    assert db.scalar(
        services.select(OracleCall).where(
            OracleCall.task_id == room.task.id, OracleCall.status == "pending"
        )
    ) is None


def test_oracle_runtime_success_uses_the_configured_model(db, room, monkeypatch):
    import agents.oracle as oracle_module

    human = actor_for(room, "human")
    call, _ = services.create_oracle_call(
        db, get_settings(), human, question="Which path?", mode="ordinary"
    )
    db.commit()
    services.say(db, human, "Fresh room signal for oracle")
    db.commit()
    seen = {}

    class FakeReply(types.SimpleNamespace):
        content = "Use the simplest path."
        input_tokens = 100
        output_tokens = 20

    class FakeClient:
        def __init__(self, **kwargs):
            seen.update(kwargs)

        async def chat(self, messages, tools=None):
            seen["messages"] = messages
            return FakeReply()

    monkeypatch.setattr(oracle_module, "ModelClient", FakeClient)
    asyncio.run(oracle_module.run_oracle_call(call.id, get_settings()))
    db.expire_all()
    reloaded = db.get(OracleCall, call.id)
    assert reloaded.status == "succeeded"
    assert reloaded.answer == "Use the simplest path."
    assert seen["model"] == "test-model"
    assert "Fresh room signal for oracle" in seen["messages"][1]["content"]
    assert "## Current room noise" in seen["messages"][1]["content"]
    assert "## Question\nWhich path?" in seen["messages"][1]["content"]
    assert "ORACLE" not in seen["messages"][0]["content"]
    assert "## Selected project context" in seen["messages"][1]["content"] or "coordination context" in seen["messages"][1]["content"].lower()


def test_concurrent_oracle_workers_only_send_one_request(db, room, monkeypatch):
    import agents.oracle as oracle_module

    call, _ = services.create_oracle_call(
        db, get_settings(), actor_for(room, "human"), question="Advice?", mode="ordinary"
    )
    db.commit()
    attempts = []

    class Client:
        def __init__(self, **kwargs):
            pass

        async def chat(self, messages, tools=None):
            attempts.append(1)
            # Invoke another worker while the first paid request is in flight.
            await oracle_module.run_oracle_call(call.id, get_settings())
            return types.SimpleNamespace(content="Advice", input_tokens=10, output_tokens=10)

    monkeypatch.setattr(oracle_module, "ModelClient", Client)
    asyncio.run(oracle_module.run_oracle_call(call.id, get_settings()))
    assert len(attempts) == 1
    db.expire_all()
    assert db.get(OracleCall, call.id).status == "succeeded"


def test_oracle_endpoint_schedules_only_after_commit(db, room, monkeypatch):
    from bazaar_mesh import api, agents_bridge
    from bazaar_mesh.db import new_session
    from bazaar_mesh.schemas import OracleAsk

    monkeypatch.setattr(api, "resolve_actor", lambda *args: actor_for(room, "human"))
    scheduled = []

    def schedule(call_id):
        with new_session() as other:
            assert other.get(OracleCall, call_id).status == "pending"
        scheduled.append(call_id)

    monkeypatch.setattr(agents_bridge, "schedule_oracle", schedule)
    args = (room.task.id, OracleAsk(question="Advice?"), None, "same-key", db)
    first = api.oracle_ordinary_endpoint(*args)
    second = api.oracle_ordinary_endpoint(*args)
    assert first == second
    assert scheduled == [first["entity"]["id"]]
