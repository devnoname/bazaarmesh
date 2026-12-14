from __future__ import annotations

import asyncio
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from bazaar_mesh import mcp as mcp_module
from bazaar_mesh.main import app
from bazaar_mesh.room_document import DEFAULT_DOCUMENT, read_document
from tests.conftest import join_external


def test_document_initialization_and_no_clobber(app_settings, room):
    path = app_settings.data_dir / "rooms" / room.task.id / "BAZAAR.md"
    assert path.read_text() == DEFAULT_DOCUMENT
    path.write_text("custom", encoding="utf-8")
    assert read_document(app_settings, room.task.id) == "custom"
    path.unlink()
    assert read_document(app_settings, room.task.id) == DEFAULT_DOCUMENT


def test_http_document_authorization(db, app_settings, room):
    _, token = join_external(db, room)
    client = TestClient(app)
    url = f"/api/rooms/{room.task.id}/document"
    assert client.get(url).status_code == 401
    assert client.get(url, headers={"Authorization": f"Bearer {token}"}).json()["content"] == DEFAULT_DOCUMENT
    assert client.put(url, json={"content": "agent"}, headers={"Authorization": f"Bearer {token}"}).status_code == 403
    assert client.post(f"/api/rooms/{room.task.id}/login", json={"owner_key": room.owner_key}).status_code == 200
    assert client.put(url, json={"content": "human notes"}).status_code == 200
    assert client.get(url).json()["content"] == "human notes"


def test_mcp_document(db, app_settings, room):
    _, token = join_external(db, room)
    ctx = SimpleNamespace(headers={"authorization": f"Bearer {token}"})
    assert asyncio.run(mcp_module.get_room_document(ctx=ctx))["content"] == DEFAULT_DOCUMENT


def test_symlink_target_not_read(app_settings, room, tmp_path):
    path = app_settings.data_dir / "rooms" / room.task.id / "BAZAAR.md"
    secret = tmp_path / "secret"
    secret.write_text("secret")
    path.unlink()
    path.symlink_to(secret)
    with pytest.raises(OSError):
        read_document(app_settings, room.task.id)
