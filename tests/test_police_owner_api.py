from types import SimpleNamespace

import pytest

from bazaar_mesh import api
from bazaar_mesh.auth import hash_secret
from bazaar_mesh.errors import Forbidden
from bazaar_mesh.models import Participant, PoliceImmunity, PoliceWarning, Task
from bazaar_mesh.police import evict


def test_owner_police_status_is_room_scoped_and_restore_returns_token(db, room, monkeypatch):
    target = Participant(task_id=room.task.id, name='external', type='external', role='external')
    other = Task(id='other', title='other', owner_key_hash='a', task_key_hash='b')
    db.add_all([target, other])
    db.flush()
    outsider = Participant(task_id=other.id, name='other', type='external', role='external')
    db.add(outsider)
    db.flush()
    db.add_all([
        PoliceWarning(task_id=room.task.id, participant_id=target.id, issued_by=room.human.id, reason='local'),
        PoliceWarning(task_id=other.id, participant_id=outsider.id, issued_by=outsider.id, reason='private'),
        PoliceImmunity(task_id=room.task.id, participant_id=target.id, granted_by=room.human.id),
    ])
    db.flush()
    monkeypatch.setattr(api, 'resolve_actor', lambda *a, **kw: SimpleNamespace(type='human', role='human', id=room.human.id))
    status = api.police_status(room.task.id, None, db)
    assert [w['reason'] for w in status['warnings']] == ['local']
    assert status['protected_participant_ids'] == [target.id]
    evict(db, room.task.id, room.human.id, target.id, expected_version=target.version)
    result = api.police_restore(room.task.id, target.id, api.PoliceRestore(expected_version=target.version), None, db)
    assert result['participant']['presence'] == 'active'
    assert hash_secret(result['token']) == target.token_hash
    monkeypatch.setattr(api, 'resolve_actor', lambda *a, **kw: SimpleNamespace(type='external', role='external'))
    with pytest.raises(Forbidden):
        api.police_status(room.task.id, None, db)
