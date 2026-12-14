import pytest

from agents.external import ExternalAgent, ExternalAgentConfig
from agents.model import ToolCall
from agents.runtime import RuntimeManager
from bazaar_mesh import agents_bridge, api
from bazaar_mesh.config import Settings
from bazaar_mesh.models import ManagedAgent
from bazaar_mesh.permissions import Actor
from bazaar_mesh.schemas import AgentLaunch


@pytest.mark.asyncio
async def test_project_tools_confine_paths_and_skip_symlinks(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "hello.txt").write_text("hello world")
    (root / ".git").mkdir()
    (root / ".git" / "config").write_text("secret")
    (tmp_path / "secret").write_text("outside")
    (root / "link").symlink_to(tmp_path / "secret")
    agent = ExternalAgent(ExternalAgentConfig(server="http://local", task_id="r", name="a", role="r", prompt="", repo_path=str(root)))
    async def call(name, **args):
        return await agent._execute(None, ToolCall("1", name, args))
    assert (await call("read_project_file", path="hello.txt"))["content"] == "hello world"
    assert (await call("list_project_files"))["files"] == ["hello.txt"]
    for path in ("../secret", "link", ".git/config", str(tmp_path / "secret")):
        assert "error" in await call("read_project_file", path=path)
    assert "error" in await call("read_project_file", path="hello.txt", max_chars=-1)


@pytest.mark.asyncio
@pytest.mark.parametrize("workspace_exists,source_exists", [(True, True), (False, True), (False, False)])
async def test_launch_passes_room_repository_to_child(db, room, monkeypatch, tmp_path, workspace_exists, source_exists):
    monkeypatch.setattr(api, "resolve_actor", lambda *args, **kwargs: Actor(participant=room.human, task=room.task))
    monkeypatch.setattr(agents_bridge, "launch_managed", lambda *args, **kwargs: None)
    workspace, source = tmp_path / "workspace", tmp_path / "source"
    if workspace_exists:
        (workspace / ".git").mkdir(parents=True)
    if source_exists:
        (source / ".git").mkdir(parents=True)
    room.task.workspace_path = str(workspace)
    room.task.repo_path = str(source)
    db.commit()
    result = api.managed_agent_launch_endpoint(room.task.id, AgentLaunch(name="review", prompt="review"), None, db)
    managed_id = result["entity"]["id"]
    participant_id = db.get(ManagedAgent, managed_id).participant_id
    captured = []
    async def spawn(*args, **kwargs):
        captured.extend(args)
        raise RuntimeError("test: no process")
    monkeypatch.setattr("agents.runtime.asyncio.create_subprocess_exec", spawn)
    manager = RuntimeManager(Settings(data_dir=tmp_path))
    await manager.launch_managed(managed_id, "token", participant_id, "prompt", "reviewer", "review", "provider", "model", "url", "KEY", 0.4)
    expected = workspace if workspace_exists else source if source_exists else None
    if expected:
        assert captured[captured.index("--repo-path") + 1] == str(expected)
    else:
        assert "--repo-path" not in captured
