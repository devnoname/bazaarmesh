import asyncio

import httpx
import pytest

from agents import runtime
from agents.client import RoomClient
from agents.model import ModelReply, ToolCall
from bazaar_mesh.main import app


@pytest.mark.asyncio
async def test_builtin_loop_uses_authenticated_http_for_snapshot_and_action(app_settings, room, monkeypatch):
    transport = httpx.ASGITransport(app=app)
    seen = []
    class TestRoomClient(RoomClient):
        def __init__(self, server, task_id, token):
            assert token
            super().__init__(server, task_id, token, transport=transport)
        async def call_tool(self, name, args):
            seen.append(name)
            return await super().call_tool(name, args)

    calls = 0
    async def chat(self, messages, *, tools):
        nonlocal calls
        calls += 1
        if calls == 1:
            return ModelReply("", [ToolCall("1", "say", {"body": "builtin over HTTP"})])
        return ModelReply("NO_ACTION")

    monkeypatch.setattr(runtime, "RoomClient", TestRoomClient)
    monkeypatch.setattr(runtime.ModelClient, "chat", chat)
    manager = runtime.RuntimeManager(app_settings)
    loop = runtime.BuiltInLoop(manager, room.task.id, "meta")
    loop.start()
    try:
        async with asyncio.timeout(5):
            while "say" not in seen or calls < 2:
                await asyncio.sleep(0.01)
        bootstrap = manager.builtin_bootstrap(room.task.id, "meta")
        async with TestRoomClient("http://test", room.task.id, bootstrap[1]) as client:
            snapshot = await client.call_tool("get_snapshot", {})
        assert any(m["body"] == "builtin over HTTP" for m in snapshot["noise"])
        assert "get_snapshot" in seen
    finally:
        await loop.stop()
