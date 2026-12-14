from fastapi.testclient import TestClient

from bazaar_mesh.main import app
from bazaar_mesh.schemas import CreateRoom
from bazaar_mesh.services import create_room


def test_multiple_room_sessions_and_scoped_logout(db, app_settings, room):
    other, other_key, _ = create_room(db, app_settings, CreateRoom(title="Other"))
    db.commit()
    client = TestClient(app)
    first = f"/api/rooms/{room.task.id}"
    second = f"/api/rooms/{other.id}"
    for base, key in [(first, room.owner_key), (second, other_key)]:
        response = client.post(f"{base}/login", json={"owner_key": key})
        assert response.status_code == 200
        assert "httponly" in response.headers["set-cookie"].lower()
        assert key not in response.headers["set-cookie"]
    assert client.get(f"{first}/session").status_code == 200
    assert client.get(f"{second}/session").status_code == 200
    client.post(f"{first}/logout")
    assert client.get(f"{first}/session").status_code == 401
    assert client.get(f"{second}/session").status_code == 200
