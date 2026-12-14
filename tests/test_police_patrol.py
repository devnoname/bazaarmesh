from datetime import UTC, datetime, timedelta

import pytest

from agents.runtime import BuiltInLoop, patrol_candidates, tools_for


def test_patrol_requires_known_disconnect_and_no_protection():
    now = datetime(2026, 1, 2, tzinfo=UTC)
    person = {"id": 1, "type": "external", "role": "external", "presence": "active", "connected": False, "immune": False, "paused": False, "last_seen": (now - timedelta(hours=25)).isoformat()}
    snapshot = {"task": {"state": "open"}, "participants": [person]}
    assert patrol_candidates(snapshot, 9, now=now) == [person]
    for key, value in [("connected", None), ("immune", None), ("paused", None), ("type", "builtin"), ("last_seen", None), ("last_seen", (now - timedelta(hours=24)).isoformat())]:
        assert not patrol_candidates({"task": {"state": "open"}, "participants": [{**person, key: value}]}, 9, now=now)
    assert not patrol_candidates({"task": {"state": "paused"}, "participants": [person]}, 9, now=now)


def test_police_has_no_privileged_or_repository_tools():
    names = {tool["function"]["name"] for tool in tools_for("police")}
    assert not names.intersection({"run_command", "write_file", "manage_participant", "issue_verdict", "make_decision"})


@pytest.mark.asyncio
async def test_no_candidates_never_constructs_model(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError("model must not be constructed")
    monkeypatch.setattr("agents.runtime.ModelClient", fail)
    loop = BuiltInLoop(None, "room", "police")
    reply = await loop._think({"noise": []}, {}, "en", 9)
    assert reply.content == "NO_ACTION"
    person = {"id": 1, "type": "external", "role": "external", "presence": "active", "connected": False, "immune": False, "paused": False, "last_seen": "2020-01-01T00:00:00Z"}
    reply = await loop._think({"task": {"state": "open"}, "participants": [person]}, {}, "en", 9)
    assert reply.content == "NO_ACTION"
