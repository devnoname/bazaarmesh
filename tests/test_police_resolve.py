from datetime import timedelta

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import Session

from bazaar_mesh.errors import Conflict, Forbidden
from bazaar_mesh.models import Base, Participant, Task, utcnow
from bazaar_mesh.police import evict, resolve, warn


def test_resolved_warning_cannot_authorize_eviction():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Task(id='room', title='room', owner_key_hash='a', task_key_hash='b'))
        db.flush()
        police = Participant(task_id='room', name='police', type='builtin', role='police')
        target = Participant(task_id='room', name='agent', type='external', role='reviewer')
        db.add_all([police, target])
        db.flush()
        warning = warn(db, 'room', police.id, target.id, 'reason')
        warning.created_at = utcnow() - timedelta(hours=25)
        with pytest.raises(Forbidden):
            resolve(db, 'room', target.id, warning.id)
        resolve(db, 'room', police.id, warning.id)
        # Police eviction is currently fail-closed even with an aged warning.
        with pytest.raises(Forbidden):
            evict(db, 'room', police.id, target.id, warning_id=warning.id, expected_version=target.version)
