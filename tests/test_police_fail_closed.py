from datetime import timedelta

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import Session

from bazaar_mesh.errors import Forbidden
from bazaar_mesh.models import Base, Event, Participant, Task, WorkItem, utcnow
from bazaar_mesh.police import evict, set_immunity, warn


@pytest.mark.parametrize('immune', [False, True])
def test_police_eviction_stays_disabled_even_with_old_warning(immune):
    engine = create_engine('sqlite://')
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        db.add(Task(id='room', title='room', owner_key_hash='a', task_key_hash='b'))
        db.flush()
        human = Participant(task_id='room', name='human', type='human', role='human')
        police = Participant(task_id='room', name='police', type='builtin', role='police')
        target = Participant(task_id='room', name='external', type='external', role='external', token_hash='original')
        db.add_all([human, police, target])
        db.flush()
        work = WorkItem(task_id='room', kind='work', title='work', author_id=target.id, participant_id=target.id)
        db.add(work)
        warning = warn(db, 'room', police.id, target.id, 'disconnected')
        warning.created_at = utcnow() - timedelta(hours=25)
        if immune:
            set_immunity(db, 'room', human.id, target.id, True)
        db.flush()
        version = target.version
        with pytest.raises(Forbidden, match='unavailable'):
            evict(db, 'room', police.id, target.id, expected_version=version, warning_id=warning.id)
        db.expire_all()
        assert target.presence == 'active'
        assert target.version == version
        assert target.token_hash == 'original'
        assert work.status == 'open'
        assert warning.evicted_at is None
        assert 'police.evicted' not in set(db.scalars(select(Event.type)))
