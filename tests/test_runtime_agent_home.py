import pytest

from agents.external import ExternalAgent, ExternalAgentConfig
from agents.home import AgentHome
from agents.model import ModelReply, ToolCall
from agents.runtime import BuiltInLoop, RuntimeManager
from bazaar_mesh.config import Settings


class FakeModel:
    instances = []

    def __init__(self, **kwargs):
        self.messages = None
        self.tools = None
        self.instances.append(self)

    async def chat(self, messages, tools):
        self.messages = messages
        self.tools = tools
        return ModelReply(content="NO_ACTION")


@pytest.mark.asyncio
async def test_builtin_home_uses_stable_participant_and_preserves_prompt(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.runtime.ModelClient", FakeModel)
    manager = RuntimeManager(Settings(data_dir=tmp_path))
    config = {"model": "m", "base_url": "url", "api_key_env": "KEY", "temperature": 0, "prompt": "original"}
    monkeypatch.setattr(manager, "builtin_config", lambda *args: config)
    loop = BuiltInLoop(manager, "room-1", "meta")
    await loop._think({}, config, "en", 42)
    assert (await loop.execute_tool(42, ToolCall("1", "write_memory", {"content": "remember"}))) == {"ok": True}
    config["prompt"] = "updated"
    await loop._think({}, config, "en", 42)
    messages = FakeModel.instances[-1].messages
    assert "updated" in messages[0]["content"]
    assert "original" in messages[1]["content"] and "remember" in messages[1]["content"]
    assert AgentHome(tmp_path, "room-1", "42", "ignored").instructions() == "original"
    assert AgentHome(tmp_path, "room-1", "43", "other").memory() == ""


@pytest.mark.asyncio
async def test_managed_external_home_and_unmanaged_disabled(tmp_path, monkeypatch):
    monkeypatch.setattr("agents.external.ModelClient", FakeModel)
    config = ExternalAgentConfig(server="http://local", task_id="room-1", name="same", role="reviewer", prompt="personality", managed_participant_id=7, managed_data_dir=str(tmp_path))
    agent = ExternalAgent(config)
    assert await agent._execute(None, ToolCall("1", "write_note", {"name": "plan.md", "content": "plan"})) == {"ok": True}
    assert await agent._execute(None, ToolCall("2", "write_memory", {"content": "fact"})) == {"ok": True}
    restarted = ExternalAgent(config)
    await restarted.think_and_act(None, {})
    assert "fact" in restarted.client.messages[1]["content"]
    assert (await restarted._execute(None, ToolCall("3", "read_note", {"name": "plan.md"}))) == {"content": "plan"}
    config.managed_participant_id = None
    unmanaged = ExternalAgent(config)
    await unmanaged.think_and_act(None, {})
    assert "read_memory" not in {t["function"]["name"] for t in unmanaged.client.tools}
    assert "error" in await unmanaged._execute(None, ToolCall("4", "read_memory", {}))
