import asyncio

import pytest

from agents.model import ModelReply, ToolCall
from agents.runtime import BuiltInLoop, RuntimeManager
from bazaar_mesh.services import get_agent_config


@pytest.mark.asyncio
async def test_pause_during_model_prevents_tools_and_resume_retries(tmp_path, monkeypatch):
    from bazaar_mesh.config import Settings
    manager = RuntimeManager(Settings(data_dir=tmp_path))
    config = {"model": "m", "base_url": "url", "api_key_env": "KEY", "temperature": 0,
              "prompt": "prompt", "enabled": True, "runtime_paused": False}
    monkeypatch.setattr(manager, "builtin_config", lambda *args: config.copy())
    entered, release = asyncio.Event(), asyncio.Event()

    class Model:
        def __init__(self, **kwargs):
            pass

        async def chat(self, messages, tools):
            entered.set()
            await release.wait()
            return ModelReply(content="", tool_calls=[ToolCall("1", "say", {"body": "hello"})])

    monkeypatch.setattr("agents.runtime.ModelClient", Model)
    loop = BuiltInLoop(manager, "room", "meta")
    calls = []
    async def execute(*args):
        calls.append(args)
        config["runtime_paused"] = True
        return {}
    monkeypatch.setattr(loop, "execute_tool", execute)
    pending = asyncio.create_task(loop._think({}, config, "en", 1))
    await entered.wait()
    config["runtime_paused"] = True
    release.set()
    assert await pending is None
    assert not calls
    config["runtime_paused"] = False
    assert await loop._think({}, config, "en", 1) is None
    assert len(calls) == 1


def test_runtime_manager_reads_persisted_preferences(db, room, app_settings):
    config = get_agent_config(db, room.task.id, "meta")
    config.runtime_paused = True
    config.runtime_interval_seconds = 12
    db.commit()
    manager = RuntimeManager(app_settings)
    assert manager.builtin_config(room.task.id, "meta")["runtime_paused"] is True
    assert manager.builtin_config(room.task.id, "meta")["runtime_interval_seconds"] == 12
    config.runtime_paused = False
    config.runtime_interval_seconds = None
    db.commit()
    assert manager.builtin_config(room.task.id, "meta")["runtime_paused"] is False
    assert manager.builtin_config(room.task.id, "meta")["runtime_interval_seconds"] is None


@pytest.mark.asyncio
async def test_builtin_interval_is_after_cycle_and_pause_resumes(monkeypatch, app_settings):
    import agents.runtime as runtime
    manager = RuntimeManager(app_settings)
    loop = BuiltInLoop(manager, "room", "meta")
    config = {"enabled": True, "ready": True, "runtime_paused": True, "runtime_interval_seconds": 12}
    monkeypatch.setattr(manager, "builtin_bootstrap", lambda *args: (1, "token"))
    monkeypatch.setattr(manager, "builtin_config", lambda *args: config.copy())
    events = []
    class Room:
        def __init__(self, *args): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *args): pass
        async def call_tool(self, *args):
            return {"task": {"state": "open", "communication_language": "en"}, "participants": [{"id": 1, "presence": "active"}], "snapshot_seq": 1}
    monkeypatch.setattr(runtime, "RoomClient", Room)
    import agents.private
    async def private_reply(*args):
        return False
    monkeypatch.setattr(agents.private, "reply_to_owner", private_reply)
    config.update(model="test", base_url="http://localhost", api_key_env="TEST_KEY", temperature=0.1, prompt="")
    async def think(*args):
        events.append("think")
        return ModelReply(content="NO_ACTION")
    monkeypatch.setattr(loop, "_think", think)
    async def sleep(delay):
        events.append(delay)
        if len(events) == 1:
            config["runtime_paused"] = False
        else:
            loop._stop.set()
    monkeypatch.setattr(runtime.asyncio, "sleep", sleep)
    await loop.run()
    assert events == [app_settings.agent_poll_seconds, "think", 12]
