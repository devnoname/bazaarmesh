"""Version arithmetic and real Git tag publication in disposable repositories."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import select

from bazaar_mesh import services
from bazaar_mesh.errors import Conflict, Forbidden
from bazaar_mesh.models import Message, Release
from bazaar_mesh.repository import next_version, parse_version
from tests.conftest import actor_for, run_git


@pytest.mark.parametrize(
    ("current", "expected"),
    [
        (None, "0.0.1"),
        ("0.0.1", "0.0.2"),
        ("0.0.99", "0.0.100"),
        ("0.0.100", "0.1.0"),
        ("0.1.0", "0.1.1"),
        ("0.9.100", "0.10.0"),
        ("0.10.0", "0.10.1"),
        ("0.10.99", "0.10.100"),
        ("0.10.100", "1.0.0"),
    ],
)
def test_version_transitions(current, expected):
    assert next_version(current) == expected


def test_invalid_versions_are_rejected():
    assert parse_version("1.2") is None
    assert parse_version("v1.2.3") is None
    assert parse_version("1.2.3.4") is None
    with pytest.raises(ValueError):
        parse_version("0.0.101")


def make_remote(git_repo: Path) -> Path:
    run_git(git_repo, "tag", "-d", "0.0.1")
    remote = git_repo.parent / "remote.git"
    run_git(git_repo.parent, "clone", "--bare", str(git_repo), str(remote))
    return remote


def test_first_release_is_a_plain_semver_git_tag(db, room, app_settings, git_repo: Path):
    room.task.repo_url = str(make_remote(git_repo))
    db.commit()

    release, message = services.publish_release(
        db,
        app_settings,
        actor_for(room, "coder"),
        summary="First useful slice",
        pr_url="https://example.com/acme/project/pull/1",
    )
    db.commit()
    assert release.version == "0.0.1"
    assert release.tag == "0.0.1"
    assert not release.tag.startswith("v")
    assert release.commit_sha
    assert room.task.current_tag == "0.0.1"
    assert message.kind == "release"
    assert "Release 0.0.1 published" in message.body

    snapshot = services.build_snapshot(db, room.task, history=20)
    assert snapshot["project"]["current_tag"] == "0.0.1"
    assert snapshot["project"]["previous_release"]["version"] == "0.0.1"
    assert snapshot["releases"][0]["version"] == "0.0.1"

    tags = run_git(Path(room.task.workspace_path or app_settings.workspace_root / room.task.id), "tag", "--list").stdout.split()
    assert "0.0.1" in tags


def test_releases_never_overwrite_existing_tags(db, room, app_settings, git_repo: Path):
    room.task.repo_url = str(make_remote(git_repo))
    coder = actor_for(room, "coder")
    db.commit()

    first, _ = services.publish_release(
        db, app_settings, coder, summary="First", pr_url=None
    )
    db.commit()
    second, _ = services.publish_release(
        db, app_settings, coder, summary="Second", pr_url=None
    )
    db.commit()
    assert (first.version, second.version) == ("0.0.1", "0.0.2")

    workspace = Path(room.task.workspace_path)
    tags = run_git(workspace, "tag", "--list").stdout.split()
    assert tags.count("0.0.1") == 1
    assert tags.count("0.0.2") == 1
    records = db.scalars(
        select(Release).where(Release.task_id == room.task.id).order_by(Release.id)
    ).all()
    assert [r.version for r in records] == ["0.0.1", "0.0.2"]
    assert db.scalar(
        select(Message).where(
            Message.task_id == room.task.id, Message.kind == "release"
        )
    )
    assert [event["type"] for event in services.list_events(db, room.task.id, 0)].count(
        "release.published"
    ) == 2


def test_only_the_coder_publishes(db, room, app_settings, git_repo: Path):
    room.task.repo_path = str(git_repo)
    db.commit()
    with pytest.raises(Forbidden):
        services.publish_release(
            db, app_settings, actor_for(room, "human"), summary="Human release", pr_url=None
        )
    with pytest.raises(Forbidden):
        services.publish_release(
            db, app_settings, actor_for(room, "meta"), summary="Meta release", pr_url=None
        )


def test_release_requires_an_open_room(db, room, app_settings, git_repo: Path):
    room.task.repo_path = str(git_repo)
    room.task.state = "paused"
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.publish_release(
            db, app_settings, actor_for(room, "coder"), summary="Paused", pr_url=None
        )
    assert caught.value.code == "room_not_open"


def test_failed_tag_push_is_not_published_and_retry_reconciles(db, room, app_settings, git_repo):
    remote = make_remote(git_repo)
    hook = remote / "hooks" / "pre-receive"
    hook.write_text('#!/bin/sh\nwhile read old new ref; do\n  case "$ref" in refs/tags/*) exit 1;; esac\ndone\nexit 0\n')
    hook.chmod(0o755)
    room.task.repo_url = str(remote)
    db.commit()
    coder = actor_for(room, "coder")
    with pytest.raises(Conflict) as caught:
        services.publish_release(db, app_settings, coder, summary="Retry", pr_url=None)
    assert caught.value.code == "release_push_failed"
    assert db.scalars(select(Release)).all() == []
    assert room.task.current_tag is None
    db.commit()
    hook.unlink()
    release, _ = services.publish_release(db, app_settings, coder, summary="Retry", pr_url=None)
    db.commit()
    assert release.version == "0.0.1"
    assert run_git(remote, "rev-parse", "refs/tags/0.0.1^{commit}").stdout.strip() == release.commit_sha


def test_git_runs_without_database_transaction(db, room, app_settings, git_repo, monkeypatch):
    room.task.repo_url = str(make_remote(git_repo))
    db.commit()
    original = services.publish

    def checked(*args, **kwargs):
        assert not db.in_transaction()
        return original(*args, **kwargs)

    monkeypatch.setattr(services, "publish", checked)
    services.publish_release(db, app_settings, actor_for(room, "coder"), summary="test")


def test_release_refuses_to_commit_unrelated_flushed_work(db, room, app_settings):
    actor = actor_for(room, "coder")
    room.task.title = "Uncommitted change"
    db.flush()
    with pytest.raises(Conflict) as caught:
        services.publish_release(db, app_settings, actor, summary="No implicit commit")
    assert caught.value.code == "release_transaction_active"
    db.rollback()
    assert room.task.title == "Test room"


def test_release_rejects_master_only_repository(db, room, app_settings, git_repo):
    run_git(git_repo, "branch", "-m", "master")
    remote = git_repo.parent / "master.git"
    run_git(git_repo.parent, "clone", "--bare", str(git_repo), str(remote))
    room.task.repo_url = str(remote)
    db.commit()
    with pytest.raises(Conflict) as caught:
        services.publish_release(db, app_settings, actor_for(room, "coder"), summary="No main")
    assert caught.value.code == "release_main_required"
    assert run_git(remote, "tag", "--list").stdout.split() == ["0.0.1"]


def test_runtime_coder_release_after_actor_lookup(db, room, app_settings, git_repo):
    import asyncio
    from agents.model import ToolCall
    from agents.runtime import BuiltInLoop, RuntimeManager

    remote = make_remote(git_repo)
    room.task.repo_url = str(remote)
    db.commit()
    import httpx
    from agents.client import RoomClient
    from bazaar_mesh.main import app

    manager = RuntimeManager(app_settings)
    loop = BuiltInLoop(manager, room.task.id, "coder")
    participant_id, token = manager.builtin_bootstrap(room.task.id, "coder")

    async def publish():
        async with RoomClient("http://test", room.task.id, token, transport=httpx.ASGITransport(app=app)) as client:
            loop.room = client
            return await loop.execute_tool(participant_id, ToolCall("1", "publish_release", {"summary": "Runtime release"}))

    result = asyncio.run(publish())
    assert "error" not in result, result
    release = result["entity"]
    assert release["version"] == "0.0.1"
    db.expire_all()
    assert db.scalar(select(Release).where(Release.task_id == room.task.id)).commit_sha == release["commit_sha"]
    assert run_git(remote, "rev-parse", "refs/heads/main").stdout.strip() == release["commit_sha"]


def test_api_release_after_rollback_expiration(db, room, app_settings, git_repo, monkeypatch):
    from fastapi.testclient import TestClient
    from bazaar_mesh.auth import hash_secret
    from bazaar_mesh.main import app

    remote = make_remote(git_repo)
    room.task.repo_url = str(remote)
    room.coder.token_hash = hash_secret("coder-test-token")
    db.commit()
    import bazaar_mesh.api as api
    from sqlalchemy import inspect

    original = api.publish_release
    calls = []

    def checked(session, settings, actor, **kwargs):
        assert not session.in_transaction()
        assert inspect(actor.task).expired and inspect(actor.participant).expired
        calls.append(True)
        return original(session, settings, actor, **kwargs)

    monkeypatch.setattr(api, "publish_release", checked)
    client = TestClient(app)
    headers = {"Authorization": "Bearer coder-test-token", "Idempotency-Key": "release-test"}
    url = f"/api/rooms/{room.task.id}/releases"
    response = client.post(url, headers=headers, json={"summary": "API release"})
    assert response.status_code == 200, response.text
    retry = client.post(url, headers=headers, json={"summary": "API release"})
    assert retry.status_code == 200, retry.text
    assert retry.json() == response.json()
    assert len(calls) == 1
    assert response.json()["entity"]["commit_sha"] == run_git(remote, "rev-parse", "refs/heads/main").stdout.strip()
