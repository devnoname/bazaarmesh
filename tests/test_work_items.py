import pytest
from fastapi.testclient import TestClient

from bazaar_mesh import services
from bazaar_mesh.errors import Conflict, Forbidden, NotFound, ValidationProblem
from bazaar_mesh.schemas import CreateRoom
from bazaar_mesh.main import app
from bazaar_mesh.permissions import Actor
from bazaar_mesh.work_items import WorkItemCreate, WorkItemPatch, create_item, patch_item
from tests.conftest import actor_for, join_external


def test_work_item_permissions_versions_and_projection(db, room):
    reviewer, _ = join_external(db, room)
    actor = Actor(reviewer, room.task)
    item = create_item(db, actor, WorkItemCreate(kind="work", title="Review", participant_id=reviewer.id))
    item_id = item.id
    with pytest.raises(Forbidden):
        patch_item(db, actor_for(room, "meta"), item_id, WorkItemPatch(expected_version=1, status="completed"))
    updated = patch_item(db, actor_for(room, "human"), item_id, WorkItemPatch(expected_version=1, status="completed"))
    assert updated.version == 2
    with pytest.raises(Conflict):
        patch_item(db, actor, item_id, WorkItemPatch(expected_version=1, title="stale"))
    snapshot = services.build_snapshot(db, room.task, include_management=False)
    assert snapshot["work"][0]["status"] == "completed"
    assert snapshot["todo"] == snapshot["vacancies"] == []
    assert [e["type"] for e in services.list_events(db, room.task.id, 0)][-2:] == ["work_item.created", "work_item.updated"]
    room.task.state = "paused"
    with pytest.raises(Conflict):
        create_item(db, actor, WorkItemCreate(kind="todo", title="blocked"))
    create_item(db, actor_for(room, "human"), WorkItemCreate(kind="vacancy", title="help"))


def test_api_room_isolation_and_read_only(app_settings, db, room):
    reviewer, token = join_external(db, room)
    client = TestClient(app)
    headers = {"Authorization": f"Bearer {token}"}
    url = f"/api/rooms/{room.task.id}/work-items"
    assert client.get(url).status_code == 401
    response = client.post(url, headers=headers, json={"kind": "vacancy", "title": "Help", "desired_capabilities": ["tests"]})
    assert response.status_code == 200, response.text
    item = response.json()["entity"]
    before = client.get(f"/api/rooms/{room.task.id}/snapshot", headers=headers).json()["snapshot_seq"]
    assert client.get(url, headers=headers).json()["items"][0]["id"] == item["id"]
    after = client.get(f"/api/rooms/{room.task.id}/snapshot", headers=headers).json()["snapshot_seq"]
    assert before == after
    assert client.patch(f"{url}/{item['id']}", headers=headers, json={"expected_version": 1, "status": "withdrawn"}).status_code == 200
    assert client.patch(f"{url}/{item['id']}", headers=headers, json={"expected_version": 1, "status": "open"}).status_code == 409
    assert client.post(url, headers=headers, json={"kind": "work", "title": "bad", "participant_id": 999999}).status_code == 422


def test_cross_room_participant_and_item_are_rejected(db, app_settings, room):
    other, _, _ = services.create_room(db, app_settings, CreateRoom(title="Other"))
    db.flush()
    foreign_human = next(p for p in other.participants if p.type == "human")
    actor = actor_for(room, "human")
    with pytest.raises(ValidationProblem):
        create_item(db, actor, WorkItemCreate(kind="work", title="bad", participant_id=foreign_human.id))
    item = create_item(db, Actor(foreign_human, other), WorkItemCreate(kind="todo", title="private"))
    with pytest.raises(NotFound):
        patch_item(db, actor, item.id, WorkItemPatch(expected_version=1, title="bad"))
    assert all(row["id"] != item.id for row in services.build_snapshot(db, room.task)["todo"])
