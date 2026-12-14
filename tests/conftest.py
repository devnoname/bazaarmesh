"""Shared deterministic fixtures for bazaar mesh tests.

Every test gets a disposable SQLite database and local workspace. No network calls and no
real model credentials are used anywhere in the suite.
"""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bazaar_mesh import services  # noqa: E402
from bazaar_mesh.config import AgentDefault, ModelProfile, get_settings, reset_settings  # noqa: E402
from bazaar_mesh.db import get_engine, reset_engine  # noqa: E402
from bazaar_mesh.models import Base, Participant  # noqa: E402
from bazaar_mesh.permissions import Actor  # noqa: E402
from bazaar_mesh.schemas import CreateRoom  # noqa: E402


@pytest.fixture
def app_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    database = tmp_path / "bazaar-test.db"
    monkeypatch.setenv("BAZAAR_DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.setenv("BAZAAR_SECRET_PEPPER", "test-pepper")
    monkeypatch.setenv("BAZAAR_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("BAZAAR_WORKSPACE_ROOT", str(tmp_path / "workspaces"))
    monkeypatch.setenv("BAZAAR_AUTO_MIGRATE", "false")
    monkeypatch.setenv("BAZAAR_START_BUILTIN_AGENTS", "false")
    monkeypatch.setenv("BAZAAR_PUBLIC_URL", "http://127.0.0.1:8000")
    reset_settings()
    reset_engine()
    settings = get_settings()
    settings.model_profiles = [
        ModelProfile(
            id="test-profile",
            label="Deterministic test profile",
            model="test-model",
            base_url="http://127.0.0.1:9/v1",
            api_key_env="BAZAAR_TEST_MODEL_KEY",
            input_cost_per_mtok=1.0,
            output_cost_per_mtok=2.0,
        )
    ]
    settings.agent_defaults = {
        "meta": AgentDefault(profile_id="test-profile", temperature=0.2),
        "coder": AgentDefault(profile_id="test-profile", temperature=0.1),
        "oracle": AgentDefault(profile_id="test-profile", temperature=0.0),
    }
    engine = get_engine()
    Base.metadata.create_all(engine)
    try:
        yield settings
    finally:
        reset_engine()
        reset_settings()


@pytest.fixture
def db(app_settings) -> Session:
    factory = sessionmaker(bind=get_engine(), expire_on_commit=False, future=True)
    session = factory()
    try:
        yield session
    finally:
        session.rollback()
        session.close()


@pytest.fixture
def room(db: Session, app_settings):
    task, owner_key, task_key = services.create_room(
        db,
        app_settings,
        CreateRoom(
            title="Test room",
            description="A deterministic room for the test suite.",
            communication_language="en",
            oracle_budget_usd=10.0,
            owner_name="Test Owner",
        ),
    )
    db.commit()
    people = {
        participant.role: participant
        for participant in db.scalars(
            select(Participant).where(Participant.task_id == task.id)
        ).all()
    }
    return SimpleNamespace(
        task=task,
        owner_key=owner_key,
        task_key=task_key,
        human=people["human"],
        meta=people["meta"],
        coder=people["coder"],
    )


def actor_for(room, role: str) -> Actor:
    return Actor(participant=getattr(room, role), task=room.task)


def join_external(db: Session, room, *, name: str = "review-bot", role: str = "reviewer"):
    participant, token = services.join_room(
        db,
        room.task,
        task_key=room.task_key,
        name=name,
        role=role,
        capabilities=["review"],
    )
    db.commit()
    return participant, token


def run_git(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    process = subprocess.run(
        ["git", *args],
        cwd=cwd,
        text=True,
        capture_output=True,
        check=False,
    )
    if process.returncode != 0:
        raise AssertionError(
            f"git {' '.join(args)} failed in {cwd}: {process.stderr or process.stdout}"
        )
    return process


@pytest.fixture
def git_identity(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setenv("GIT_AUTHOR_NAME", "bazaar test")
    monkeypatch.setenv("GIT_AUTHOR_EMAIL", "test@bazaar.local")
    monkeypatch.setenv("GIT_COMMITTER_NAME", "bazaar test")
    monkeypatch.setenv("GIT_COMMITTER_EMAIL", "test@bazaar.local")


@pytest.fixture
def git_repo(tmp_path: Path, git_identity) -> Path:
    repository = tmp_path / "project"
    repository.mkdir()
    run_git(repository, "init", "-b", "main")
    (repository / "app.py").write_text("def hello():\n    return 'hello'\n", encoding="utf-8")
    (repository / "tests").mkdir()
    (repository / "tests" / "test_app.py").write_text("def test_hello():\n    assert True\n", encoding="utf-8")
    (repository / "README.md").write_text("# project\n", encoding="utf-8")
    run_git(repository, "add", "-A")
    run_git(repository, "commit", "-m", "initial")
    run_git(repository, "tag", "-a", "0.0.1", "-m", "initial release")
    return repository


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch):
    # Never let a developer's real model key or active session leak into a test.
    for name in list(os.environ):
        if name.startswith("BAZAAR_") and name not in {
            "BAZAAR_DATABASE_URL",
            "BAZAAR_SECRET_PEPPER",
            "BAZAAR_DATA_DIR",
            "BAZAAR_WORKSPACE_ROOT",
            "BAZAAR_AUTO_MIGRATE",
            "BAZAAR_START_BUILTIN_AGENTS",
            "BAZAAR_PUBLIC_URL",
        }:
            monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("BAZAAR_TEST_MODEL_KEY", "not-a-real-key")
    yield
