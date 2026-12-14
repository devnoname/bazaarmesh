import asyncio
from types import SimpleNamespace

from agents.private import reply_to_owner


class Room:
    def __init__(self):
        self.messages = [{"id": 1, "sender_id": 1, "body": "secret"}]
        self.paths = []

    async def request(self, method, path, **kwargs):
        self.paths.append((method, path))
        if method == "GET":
            return {"messages": list(self.messages)}
        assert kwargs["json"]["expected_latest_id"] == self.messages[-1]["id"]
        self.messages.append({"id": 2, "sender_id": 42, "body": kwargs["json"]["body"]})
        return self.messages[-1]


class Model:
    async def chat(self, messages, **kwargs):
        assert not kwargs  # No public or side-effecting tools available.
        assert messages[-1]["content"] == "secret"
        return SimpleNamespace(content="private reply")


def test_private_reply_is_separate_and_not_repeated():
    room = Room()
    assert asyncio.run(reply_to_owner(room, 42, Model(), "personality"))
    assert not asyncio.run(reply_to_owner(room, 42, Model(), "personality"))
    assert room.messages[-1]["body"] == "private reply"
    assert all(path == "/private-conversations/42/messages" for _, path in room.paths)
