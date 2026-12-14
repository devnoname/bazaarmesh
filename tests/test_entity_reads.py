import datetime as dt

from fastapi.testclient import TestClient
from bazaar_mesh.main import app
from bazaar_mesh.services import create_room
from bazaar_mesh.schemas import CreateRoom
from conftest import join_external


def _naive(ts):
    if ts is None:
        return ts
    return ts.replace(tzinfo=None) if ts.tzinfo else ts


def test_reads_are_scoped_and_do_not_update_presence(db, app_settings, room):
    participant, token = join_external(db, room)
    other, _, other_key = create_room(db, app_settings, CreateRoom(title="Other"))
    db.commit()
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    base = f"/api/rooms/{room.task.id}"
    before = participant.last_seen
    assert client.get(f"{base}/participants/{participant.id}").status_code == 401
    result = client.get(f"{base}/participants/{participant.id}", headers=headers)
    assert result.status_code == 200
    assert "token_hash" not in result.json()
    assert client.get(f"/api/rooms/{other.id}/participants/{participant.id}", headers=headers).status_code == 401
    assert client.get(f"{base}/participants/99999999", headers=headers).status_code == 404
    assert client.get(f"{base}/messages?before_id=1", headers=headers).json() == {"messages": []}
    db.refresh(participant)
    assert _naive(participant.last_seen) == _naive(before)
