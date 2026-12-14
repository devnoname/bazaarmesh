import asyncio
from datetime import timedelta

import pytest

from bazaar_mesh import services
from bazaar_mesh.models import OracleCall, utcnow
from tests.conftest import actor_for


def test_prompt_failure_releases_quota(db, room, app_settings, monkeypatch):
    import agents.oracle as oracle

    call, _ = services.create_oracle_call(db, app_settings, actor_for(room, "human"), question="Advice", mode="ordinary")
    db.commit()

    class BadPrompt:
        def strip(self):
            raise ValueError("prompt preparation failed")

    class Config:
        enabled = True
        model = "model"
        base_url = "http://localhost"
        prompt = BadPrompt()
        api_key_env = "TEST"
        temperature = 0
        profile_id = None

    class Client:
        def __init__(self, **kwargs):
            pass

        async def chat(self, *args, **kwargs):
            pytest.fail("provider must not be called")

    # Replace config query only, leaving database transaction behavior intact.
    from sqlalchemy.orm import Session
    scalar = Session.scalar
    monkeypatch.setattr(Session, "scalar", lambda self, statement, *a, **kw: Config() if "agent_configs" in str(statement) else scalar(self, statement, *a, **kw))
    monkeypatch.setattr(oracle, "ModelClient", Client)
    asyncio.run(oracle.run_oracle_call(call.id, app_settings))
    db.expire_all()
    assert not db.get(OracleCall, call.id).quota_released  # Human calls never reserve quota.
    monkeypatch.setattr(Session, "scalar", scalar)
    assert services.build_snapshot(db, room.task)["oracle"]["quota_available"]
    services.create_oracle_call(db, app_settings, actor_for(room, "human"), question="Retry", mode="ordinary")


@pytest.mark.parametrize("outcome", ["success", "failure"])
def test_stop_restores_preexisting_pause(db, room, app_settings, outcome):
    room.task.state = "paused"
    db.commit()
    human = actor_for(room, "human")
    call, _ = services.create_oracle_call(db, app_settings, human, question="Advice", mode="stop")
    db.commit()
    if outcome == "success":
        services.complete_oracle_call(db, call.id, answer="Advice", input_tokens=1, output_tokens=1, cost_usd=0)
    else:
        services.fail_oracle_call(db, call.id, "failed", before_submission=True)
        services.resume_after_failed_oracle(db, human, call)
    db.commit()
    assert room.task.state == "paused"


def test_quota_snapshot_tracks_reservation_submission_and_expiry(db, room, app_settings):
    actor = actor_for(room, "meta")
    assert services.build_snapshot(db, room.task)["oracle"]["available"]
    call, _ = services.create_oracle_call(db, app_settings, actor, question="Advice", mode="ordinary")
    db.commit()
    info = services.build_snapshot(db, room.task)["oracle"]
    assert not info["available"] and info["quota_pending"] and info["next_available_at"] is None
    call.status = "succeeded"
    call.quota_at = utcnow()
    db.commit()
    info = services.build_snapshot(db, room.task)["oracle"]
    assert not info["available"] and not info["quota_pending"] and info["next_available_at"]
    call.quota_at = utcnow() - timedelta(hours=25)
    db.commit()
    assert services.build_snapshot(db, room.task)["oracle"]["available"]
