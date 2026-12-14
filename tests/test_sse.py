"""Regression tests for the SSE reconnect cursor and emitted frames."""

import asyncio
import json
from unittest.mock import AsyncMock

import pytest
from starlette.requests import Request

from bazaar_mesh import api, services
from tests.conftest import actor_for, join_external


@pytest.mark.parametrize(
    ("after", "last_event_id", "expected"),
    [
        (0, None, [1, 2, 3, 4]),
        (0, "1", [2, 3, 4]),
        (1, "2", [3, 4]),
        (2, "1", [3, 4]),
        (1, "invalid", [2, 3, 4]),
        (-5, "-2", [1, 2, 3, 4]),
        (0, "4", []),
    ],
)
def test_stream_reconnect_cursor(db, room, monkeypatch, after, last_event_id, expected):
    _, token = join_external(db, room)
    human = actor_for(room, "human")
    services.say(db, human, "one")
    db.commit()
    assert room.task.latest_seq == 4

    headers = [(b"authorization", f"Bearer {token}".encode())]
    if last_event_id is not None:
        headers.append((b"last-event-id", last_event_id.encode()))
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": headers})
    # Stop after one database batch, including when the cursor is already caught up.
    request.is_disconnected = AsyncMock(side_effect=[False, True])

    async def no_sleep(_seconds):
        pass

    monkeypatch.setattr(api.asyncio, "sleep", no_sleep)
    async def collect_frames():
        response = await api.stream_endpoint(room.task.id, after=after, request=request)
        assert response.media_type == "text/event-stream"
        return [frame async for frame in response.body_iterator]

    frames = asyncio.run(collect_frames())

    sequences = []
    for frame in frames:
        lines = frame.splitlines()
        assert len(lines) == 4 and lines[-1] == ""
        assert lines[0].startswith("id: ")
        assert lines[1].startswith("event: ")
        assert lines[2].startswith("data: ")
        data = json.loads(lines[2][len("data: "):])
        seq = int(lines[0][len("id: "):])
        assert data["seq"] == seq
        assert lines[1] == f"event: {data['type']}"
        sequences.append(seq)
    assert sequences == expected
