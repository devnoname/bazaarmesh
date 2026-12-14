import os

import pytest

from agents.home import AgentHome


def test_persistence_and_separation(tmp_path):
    home = AgentHome(tmp_path, "room-1", "42", "protected")
    home.write_memory("remember")
    home.write_note("plan.md", "note")
    reopened = AgentHome(tmp_path, "room-1", "42", "new prompt")
    assert reopened.instructions() == "protected"
    assert reopened.memory() == "remember"
    assert reopened.read_note("plan.md") == "note"
    assert AgentHome(tmp_path, "room-1", "43", "other").memory() == ""
    assert AgentHome(tmp_path, "room-2", "42", "other").memory() == ""


@pytest.mark.parametrize("bad", ["..", "../escape", "/absolute", "a/b", ""])
def test_invalid_components(tmp_path, bad):
    with pytest.raises(ValueError):
        AgentHome(tmp_path, bad, "1", "instructions")
    home = AgentHome(tmp_path, "room", "1", "instructions")
    with pytest.raises(ValueError):
        home.write_note(bad, "x")


def test_symlink_escape_and_protected_file(tmp_path):
    home = AgentHome(tmp_path, "room", "1", "instructions")
    path = tmp_path / "rooms" / "room" / "1"
    outside = tmp_path / "outside"
    outside.mkdir()
    (path / "notes").symlink_to(outside, target_is_directory=True)
    with pytest.raises(OSError):
        home.write_note("x.md", "x")
    with pytest.raises(ValueError):
        home.write_note("../AGENT.md", "x")
    assert home.instructions() == "instructions"
    (path / "AGENT.md").unlink()
    (path / "AGENT.md").symlink_to(outside / "file")
    with pytest.raises(OSError):
        AgentHome(tmp_path, "room", "1", "replacement")


def test_compaction_preserves_old_memory_and_detects_stale_summary(tmp_path):
    home = AgentHome(tmp_path, "room", "1", "instructions")
    home.write_memory("original")
    with pytest.raises(ValueError):
        home.compact("stale", "summary")
    assert home.memory() == "original"
    archive = home.compact("original", "summary")
    assert (tmp_path / "rooms" / "room" / "1" / "archive" / archive).read_text() == "original"
    assert home.memory() == "summary"


def test_compaction_failure_keeps_memory(tmp_path, monkeypatch):
    home = AgentHome(tmp_path, "room", "1", "instructions")
    home.write_memory("original")
    def fail(*args, **kwargs):
        raise OSError("failure")
    monkeypatch.setattr(os, "replace", fail)
    with pytest.raises(OSError):
        home.compact("original", "summary")
    assert home.memory() == "original"
    archives = list((tmp_path / "rooms" / "room" / "1" / "archive").iterdir())
    assert len(archives) == 1 and archives[0].read_text() == "original"
