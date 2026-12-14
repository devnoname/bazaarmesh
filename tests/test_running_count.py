from types import SimpleNamespace
from unittest.mock import Mock

from bazaar_mesh.agents_bridge import running_agent_count


def test_running_count_uses_live_local_handles_and_room_membership(monkeypatch):
    live = SimpleNamespace(done=lambda: False)
    dead = SimpleNamespace(done=lambda: True)
    manager = SimpleNamespace(
        loops={"room": {"meta": SimpleNamespace(task=live), "coder": SimpleNamespace(task=dead)}},
        managed_processes={1: SimpleNamespace(returncode=None), 2: SimpleNamespace(returncode=0),
                           3: SimpleNamespace(returncode=None)},
    )
    monkeypatch.setattr("bazaar_mesh.agents_bridge._manager", lambda: manager)
    db = Mock()
    db.scalars.return_value.all.return_value = [1, 2]
    assert running_agent_count(db, "room") == 2
