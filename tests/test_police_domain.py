from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bazaar_mesh.auth import hash_secret
from bazaar_mesh.errors import Conflict, Forbidden
from bazaar_mesh.models import Base, Event, Participant, Task, WorkItem, utcnow
from bazaar_mesh.police import evict, resolve, restore, warn


def test_eviction_restore_and_audit():
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Task(id='room', title='room', owner_key_hash='a', task_key_hash='b'))
        db.flush()
        human = Participant(task_id='room', name='human', type='human', role='human')
        police = Participant(task_id='room', name='police', type='builtin', role='police')
        external = Participant(task_id='room', name='agent', type='external', role='external', token_hash=hash_secret('old'))
        db.add_all([human, police, external])
        db.flush()
        work = WorkItem(task_id='room', kind='work', title='work', author_id=external.id, participant_id=external.id)
        db.add(work)
        db.flush()
        warning = warn(db, 'room', police.id, external.id, 'reason')
        warning.created_at = utcnow() - timedelta(hours=25)
        with pytest.raises(Forbidden):
            evict(db, 'room', police.id, external.id, warning_id=warning.id, expected_version=external.version)
        evict(db, 'room', human.id, external.id, expected_version=external.version)
        db.refresh(work)
        assert external.token_hash is None and work.status == 'abandoned'
        with pytest.raises(Conflict):
            restore(db, 'room', human.id, external.id, expected_version=1)
        _, token = restore(db, 'room', human.id, external.id, expected_version=external.version)
        assert external.token_hash == hash_secret(token) and external.token_hash != hash_secret('old')
        assert warning.resolved_at is not None
        assert set(db.scalars(select(Event.type))) >= {'police.warning', 'police.evicted', 'police.restored'}
        with pytest.raises(Conflict):
            resolve(db, 'room', human.id, warning.id)
        db.get(Task, 'room').state = 'paused'
        db.flush()
        with pytest.raises(Conflict):
            evict(db, 'room', human.id, external.id, expected_version=external.version)
