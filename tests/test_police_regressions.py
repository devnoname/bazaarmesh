import asyncio
from types import SimpleNamespace

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from bazaar_mesh import api, agents_bridge
import bazaar_mesh.mcp as mcp_module
from bazaar_mesh.auth import hash_secret
from bazaar_mesh.errors import NotFound
from bazaar_mesh.models import ManagedAgent, Participant, PoliceWarning, Task
from bazaar_mesh.police import evict
from tests.conftest import join_external
from tests.test_mcp import context_for


def test_warning_must_belong_to_target_and_room(db, room):
    target, _ = join_external(db, room)
    other, _ = join_external(db, room, name='other')
    warning = PoliceWarning(task_id=room.task.id, participant_id=other.id, issued_by=room.human.id, reason='other')
    db.add(warning)
    db.flush()
    with pytest.raises(NotFound):
        evict(db, room.task.id, room.human.id, target.id, expected_version=target.version, warning_id=warning.id)
    assert target.presence == 'active'
    own = PoliceWarning(task_id=room.task.id, participant_id=target.id, issued_by=room.human.id, reason='own')
    db.add(own)
    db.flush()
    evict(db, room.task.id, room.human.id, target.id, expected_version=target.version, warning_id=own.id)
    assert own.evicted_at is not None
    assert warning.evicted_at is None


def test_mcp_restore_returns_usable_token_and_rejects_cross_room(db, room):
    target, old_token = join_external(db, room)
    human_token = 'human-token'
    room.human.token_hash = hash_secret(human_token)
    other = Task(id='another-room', title='other', owner_key_hash='a', task_key_hash='b')
    db.add(other)
    db.flush()
    outsider = Participant(task_id=other.id, name='outsider', type='external', role='reviewer', presence='kicked')
    db.add(outsider)
    db.flush()
    evict(db, room.task.id, room.human.id, target.id, expected_version=target.version)
    version, outsider_id = target.version, outsider.id
    db.commit()
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.police_restore(outsider_id, expected_version=outsider.version, ctx=context_for(human_token)))
    result = asyncio.run(mcp_module.police_restore(target.id, expected_version=version, ctx=context_for(human_token)))
    assert result['participant']['presence'] == 'active'
    assert result['token'] != old_token
    assert asyncio.run(mcp_module.get_snapshot(ctx=context_for(result['token'])))['task']['id'] == room.task.id
    with pytest.raises(ToolError):
        asyncio.run(mcp_module.get_snapshot(ctx=context_for(old_token)))


def test_http_evict_waits_for_managed_stop(db, room, monkeypatch):
    target, _ = join_external(db, room)
    managed = ManagedAgent(task_id=room.task.id, participant_id=target.id, name='managed', role='reviewer')
    db.add(managed)
    db.flush()
    monkeypatch.setattr(api, 'resolve_actor', lambda *a, **kw: SimpleNamespace(id=room.human.id))
    stopped = []
    async def stop(managed_id):
        stopped.append(managed_id)
    monkeypatch.setattr(agents_bridge, 'stop_managed', stop)
    result = asyncio.run(api.police_evict(room.task.id, target.id, api.PoliceEviction(expected_version=target.version), None, db))
    assert result['participant']['presence'] == 'kicked'
    assert stopped == [managed.id]
