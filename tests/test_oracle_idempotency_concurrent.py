from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

from sqlalchemy.orm import Session

from bazaar_mesh import api, agents_bridge
from bazaar_mesh.db import get_engine
from bazaar_mesh.models import Participant, Task
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import OracleAsk


def test_concurrent_same_key_returns_same_result(db, room, monkeypatch):
    task_id, actor_id = room.task.id, room.human.id
    barrier = Barrier(2)
    scheduled = []
    lock = Lock()

    def resolve(session, *_):
        return Actor(task=session.get(Task, task_id), participant=session.get(Participant, actor_id))

    def schedule(call_id):
        with lock:
            scheduled.append(call_id)

    monkeypatch.setattr(api, "resolve_actor", resolve)
    monkeypatch.setattr(agents_bridge, "schedule_oracle", schedule)

    def attempt():
        with Session(get_engine(), expire_on_commit=False) as session:
            barrier.wait()
            return api.oracle_ordinary_endpoint(task_id, OracleAsk(question="Advice?"), None, "same-key", session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: attempt(), range(2)))
    assert results[0] == results[1]
    assert scheduled == [results[0]["entity"]["id"]]
