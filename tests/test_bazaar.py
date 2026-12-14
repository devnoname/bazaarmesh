import asyncio
import json

from fastapi.testclient import TestClient
from sqlalchemy import event

from bazaar_mesh.main import app
from bazaar_mesh import mcp as mcp_module, services
from tests.conftest import join_external
from tests.test_mcp import context_for


def test_bazaar_http_mcp_parity_and_read_only(db, room):
    participant, token = join_external(db, room)
    services.say(db, services.Actor(participant=participant, task=room.task), "Hello bazaar")
    db.commit()
    writes = []
    engine = db.get_bind()

    def track(conn, cursor, statement, parameters, context, executemany):
        if statement.lstrip().upper().startswith(("UPDATE ", "INSERT ", "DELETE ")):
            writes.append(statement)

    event.listen(engine, "before_cursor_execute", track)
    try:
        client = TestClient(app)
        response = client.get(f"/api/rooms/{room.task.id}/bazaar", headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 200
        result = response.json()
        assert result == asyncio.run(mcp_module.get_bazaar(ctx=context_for(token)))
        assert client.get(f"/api/rooms/{room.task.id}/snapshot", headers={"Authorization": f"Bearer {token}"}).status_code == 200
        assert not writes
        assert result["data"]["noise"][-1]["body"] == "Hello bazaar"
        encoded = json.dumps(result)
        for secret in (room.owner_key, room.task_key, token, "managed_agents", "repo_path", "token_hash"):
            assert secret not in encoded
        assert client.get(f"/api/rooms/{room.task.id}/bazaar").status_code == 401
    finally:
        event.remove(engine, "before_cursor_execute", track)


def test_inactive_cookie_cannot_read_snapshot_or_bazaar(db, room, app_settings):
    _, token = services.open_human_session(db, room.task, room.owner_key)
    room.human.presence = "left"
    db.commit()
    client = TestClient(app)
    for endpoint in ("snapshot", "bazaar"):
        response = client.get(f"/api/rooms/{room.task.id}/{endpoint}", cookies={app_settings.session_cookie: token})
        assert response.status_code == 403
    db.refresh(room.human)
    assert room.human.presence == "left"


def test_bazaar_public_coordination_and_markdown(db, room, monkeypatch):
    from bazaar_mesh import bazaar

    snapshot = services.build_snapshot(db, room.task, include_management=False)
    snapshot['ideas'] = [
        {'id': 9, 'status': 'open', 'priority': 7, 'title': 'Ship', 'body': 'First'},
        {'id': 10, 'status': 'done', 'priority': 0, 'title': 'Old', 'body': ''},
    ]
    snapshot['human_attention'] = [{'id': 11, 'body': 'Choose', 'blocking': True}]
    snapshot['open_questions'] = [{'id': 11, 'body': 'Choose', 'blocking': True, 'target_type': 'human'}]
    snapshot['project']['working_pr'] = {'number': 42, 'url': 'https://example.com/pr/42'}
    snapshot['project']['previous_release'] = {'id': 3, 'tag': 'v1', 'version': '1', 'summary': 'Shipped'}
    snapshot['oracle'].update(configured=True, latest={
        'id': 4, 'mode': 'stop', 'status': 'completed', 'question': 'How?', 'answer': 'Like this',
        'created_at': None, 'completed_at': None, 'files': ['/private/secret'], 'error': 'credential-marker',
    })
    snapshot['participants'][0]['runtime'] = {'pid': 123, 'secret': 'credential-marker'}
    monkeypatch.setattr(bazaar, 'build_snapshot', lambda *args, **kwargs: snapshot)
    result = bazaar.build_bazaar(db, room.task)
    assert [idea['id'] for idea in result['data']['ideas']] == [9]
    assert result['data']['human_attention'][0]['blocking']
    assert result['data']['oracle']['latest']['answer'] == 'Like this'
    assert result['data']['project']['working_pr']['number'] == 42
    for text in ('idea#9', 'priority 7', 'question#11', 'BLOCKING', 'oracle#4', 'Like this', 'release#3', 'https://example.com/pr/42'):
        assert text in result['markdown']
    for text in ('credential-marker', '/private/secret', '"runtime"', '"pid"'):
        assert text not in json.dumps(result)
    assert 'idea#10' not in result['markdown']
