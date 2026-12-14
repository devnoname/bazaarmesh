import httpx
import pytest

from agents.client import RoomClient
from bazaar_mesh.main import app


@pytest.mark.asyncio
async def test_external_room_client_joins_reads_and_posts(app_settings, room):
    transport = httpx.ASGITransport(app=app)
    async with RoomClient("http://test", room.task.id, transport=transport) as client:
        joined = await client.call_tool("join", {"task_key": room.task_key, "name": "http-agent", "role": "reviewer", "capabilities": []})
    async with RoomClient("http://test", room.task.id, joined["token"], transport=transport) as client:
        snapshot = await client.call_tool("get_snapshot", {"history": 30})
        assert snapshot["task"]["id"] == room.task.id
        from agents.external import EXTERNAL_TOOLS
        assert "create_work_item" in {tool["function"]["name"] for tool in EXTERNAL_TOOLS}
        created = await client.call_tool("create_work_item", {"kind": "todo", "title": "External task"})
        assert created["entity"]["author_id"] == joined["participant"]["id"]
        bazaar = await client.call_tool("get_bazaar", {})
        assert any(item["id"] == created["entity"]["id"] for item in bazaar["data"]["todo"])
        await client.call_tool("say", {"body": "Hello from HTTP"})
        messages = await client.call_tool("get_messages", {"limit": 30})
        assert any(message["body"] == "Hello from HTTP" for message in messages["messages"])
        message = next(message for message in messages["messages"] if message["body"] == "Hello from HTTP")
        assert await client.call_tool("get_message", {"message_id": message["id"]}) == message
        earlier = await client.call_tool("get_messages", {"before_id": message["id"]})
        assert all(item["id"] < message["id"] for item in earlier["messages"])
        with pytest.raises(httpx.HTTPStatusError) as exc:
            await client.call_tool("get_message", {"message_id": 99999999})
        assert exc.value.response.status_code == 404
