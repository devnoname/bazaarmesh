import pytest
from pydantic import ValidationError

from bazaar_mesh import api
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import AgentConfigUpdate
from bazaar_mesh.services import get_agent_config


def test_runtime_preferences_persist_and_reset(db, room, monkeypatch):
    monkeypatch.setattr(api, "resolve_actor", lambda *args, **kwargs: Actor(participant=room.human, task=room.task))
    config = get_agent_config(db, room.task.id, "meta")
    assert config is not None
    result = api.agent_config_endpoint(room.task.id, "meta", AgentConfigUpdate(runtime_paused=True, runtime_interval_seconds=12), None, db)
    assert result["entity"]["runtime_paused"] is True
    assert result["entity"]["runtime_interval_seconds"] == 12
    db.flush()
    db.expire_all()
    config = get_agent_config(db, room.task.id, "meta")
    assert config.runtime_paused is True
    assert config.runtime_interval_seconds == 12
    result = api.agent_config_endpoint(room.task.id, "meta", AgentConfigUpdate(runtime_interval_seconds=None), None, db)
    assert result["entity"]["runtime_interval_seconds"] is None
    assert result["entity"]["runtime_paused"] is True


@pytest.mark.parametrize("value", [0, -1, 3601, float("nan"), float("inf")])
def test_runtime_interval_validation(value):
    with pytest.raises(ValidationError):
        AgentConfigUpdate(runtime_interval_seconds=value)
