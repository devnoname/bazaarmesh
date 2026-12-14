from fastapi.testclient import TestClient

from bazaar_mesh.main import app
from bazaar_mesh.models import Event, Message, PrivateMessage
from sqlalchemy import select, func
from conftest import join_external


def test_private_conversation_is_scoped_and_not_public(db, app_settings, room):
    alice, alice_token = join_external(db, room, name="alice")
    bob, bob_token = join_external(db, room, name="bob")
    owner = TestClient(app)
    assert owner.post(f"/api/rooms/{room.task.id}/login", json={"owner_key": room.owner_key}).status_code == 200
    base = f"/api/rooms/{room.task.id}"
    url = f"{base}/private-conversations/{alice.id}/messages"
    before_events = db.scalar(select(func.count()).select_from(Event))
    before_messages = db.scalar(select(func.count()).select_from(Message))
    sent = owner.post(url, json={"body": "private secret"})
    assert sent.status_code == 200
    message_id = sent.json()["id"]
    alice_client = TestClient(app, headers={"Authorization": f"Bearer {alice_token}"})
    bob_client = TestClient(app, headers={"Authorization": f"Bearer {bob_token}"})
    assert alice_client.get(url).json()["messages"][0]["id"] == message_id
    reply = alice_client.post(url, json={"body": "reply", "expected_latest_id": message_id})
    assert reply.status_code == 200
    assert reply.json()["sender_id"] == alice.id
    assert alice_client.post(url, json={"body": "duplicate", "expected_latest_id": message_id}).status_code == 409
    assert alice_client.post(url, json={"body": "unconditional"}).status_code == 422
    assert bob_client.get(url).status_code == 404
    assert bob_client.post(url, json={"body": "intrusion"}).status_code == 404
    assert TestClient(app).get(url).status_code == 401
    assert alice_client.get(f"{base}/private-conversations/{bob.id}/messages").status_code == 404
    assert "private secret" not in owner.get(f"{base}/messages").text
    assert "private secret" not in owner.get(f"{base}/events").text
    assert db.scalar(select(func.count()).select_from(Event)) == before_events
    assert db.scalar(select(func.count()).select_from(Message)) == before_messages
    assert db.scalar(select(func.count()).select_from(PrivateMessage)) == 2


def test_concurrent_private_replies_only_one_wins(db, app_settings, room):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    alice, token = join_external(db, room, name="alice")
    url = f"/api/rooms/{room.task.id}/private-conversations/{alice.id}/messages"
    owner = TestClient(app)
    owner.post(f"/api/rooms/{room.task.id}/login", json={"owner_key": room.owner_key})
    message_id = owner.post(url, json={"body": "question"}).json()["id"]
    barrier = Barrier(2)

    def reply(body):
        client = TestClient(app, headers={"Authorization": f"Bearer {token}"})
        barrier.wait()
        return client.post(url, json={"body": body, "expected_latest_id": message_id}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(reply, ["first", "second"]))
    assert sorted(results) == [200, 409]
    assert len(owner.get(url).json()["messages"]) == 2


def test_private_reply_rejects_newer_owner_turn(db, app_settings, room):
    alice, token = join_external(db, room, name="alice")
    url = f"/api/rooms/{room.task.id}/private-conversations/{alice.id}/messages"
    owner = TestClient(app)
    owner.post(f"/api/rooms/{room.task.id}/login", json={"owner_key": room.owner_key})
    first = owner.post(url, json={"body": "first"}).json()
    second = owner.post(url, json={"body": "second"}).json()
    agent = TestClient(app, headers={"Authorization": f"Bearer {token}"})
    assert agent.post(url, json={"body": "stale", "expected_latest_id": first["id"]}).status_code == 409
    assert agent.post(url, json={"body": "current", "expected_latest_id": second["id"]}).status_code == 200
