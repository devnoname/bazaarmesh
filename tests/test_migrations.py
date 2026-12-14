"""Alembic migrations work online on SQLite and render for PostgreSQL."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect

ROOT = Path(__file__).resolve().parent.parent


def alembic_config(database_url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.attributes["database_url"] = database_url
    return config


def test_sqlite_migration_creates_the_working_schema(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "migrated.db"
    config = alembic_config(f"sqlite:///{database}")
    command.upgrade(config, "head")

    engine = create_engine(f"sqlite:///{database}")
    try:
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {
            "tasks",
            "participants",
            "messages",
            "questions",
            "ideas",
            "disputes",
            "decisions",
            "oracle_calls",
            "releases",
            "agent_configs",
            "events",
            "idempotency_records",
            "browser_sessions",
            "managed_agents",
            "work_items",
            "alembic_version",
        } <= tables

        participant_indexes = {index["name"] for index in inspector.get_indexes("participants")}
        assert {"uq_active_human", "uq_active_meta", "uq_active_coder"} <= participant_indexes
        question_indexes = {index["name"] for index in inspector.get_indexes("questions")}
        assert "ix_questions_task_attention" in question_indexes

        task_columns = {column["name"] for column in inspector.get_columns("tasks")}
        assert {"repo_path", "workspace_path", "oracle_budget_usd", "latest_seq"} <= task_columns
    finally:
        engine.dispose()


def test_sqlite_migration_can_be_reversed(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    database = tmp_path / "downgraded.db"
    config = alembic_config(f"sqlite:///{database}")
    command.upgrade(config, "head")
    # Police migration deliberately refuses downgrade to avoid losing records.
    with pytest.raises(RuntimeError, match="Cannot downgrade built-in participants"):
        command.downgrade(config, "base")
    engine = create_engine(f"sqlite:///{database}")
    try:
        assert "tasks" in inspect(engine).get_table_names()
    finally:
        engine.dispose()


def test_postgresql_migration_renders_without_a_live_server(
    tmp_path: Path, monkeypatch, capsys
):
    pytest.importorskip("psycopg")
    monkeypatch.chdir(tmp_path)
    config = alembic_config("postgresql+psycopg://bazaar:secret@127.0.0.1:5432/bazaar")
    command.upgrade(config, "head", sql=True)
    sql = capsys.readouterr().out
    assert "CREATE TABLE tasks" in sql
    assert "JSONText" not in sql
    assert "uq_active_meta" in sql
    assert "postgresql_where" not in sql


def test_startup_migration_runner_uses_settings(tmp_path: Path, monkeypatch):
    from bazaar_mesh.config import reset_settings
    from bazaar_mesh.db import reset_engine
    from bazaar_mesh.migrations import run_migrations

    database = tmp_path / "startup.db"
    monkeypatch.setenv("BAZAAR_DATABASE_URL", f"sqlite:///{database}")
    monkeypatch.setenv("BAZAAR_SECRET_PEPPER", "migration-test")
    monkeypatch.setattr(sys, "argv", ["bazaar"])
    reset_settings()
    reset_engine()
    try:
        run_migrations()
        engine = create_engine(f"sqlite:///{database}")
        try:
            assert "tasks" in inspect(engine).get_table_names()
        finally:
            engine.dispose()
    finally:
        reset_settings()
        reset_engine()


def test_sqlite_participant_roles_upgrade_preserves_populated_database(tmp_path: Path):
    from sqlalchemy.exc import IntegrityError

    database = tmp_path / "populated.db"
    config = alembic_config(f"sqlite:///{database}")
    command.upgrade(config, "6b3c2f9a1d05")
    engine = create_engine(f"sqlite:///{database}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA foreign_keys=ON")
            conn.exec_driver_sql("""INSERT INTO tasks
                (id, title, description, communication_language, state, priority_cap,
                 owner_key_hash, task_key_hash, latest_seq, oracle_budget_usd,
                 oracle_spent_usd, version, created_at, updated_at)
                VALUES ('room', 'Room', '', 'en', 'open', 1, 'owner-secret',
                        'task-secret', 0, 0, 0, 1, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
            conn.exec_driver_sql("""INSERT INTO participants
                (id, task_id, name, role, type, presence, token_hash, capabilities,
                 joined_at, updated_at, version)
                VALUES (1, 'room', 'Human', 'human', 'human', 'active', 'participant-secret',
                        '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)""")
            conn.exec_driver_sql("""INSERT INTO browser_sessions
                (id, task_id, participant_id, token_hash, created_at, last_seen)
                VALUES (1, 'room', 1, 'session-secret', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP)""")
            conn.exec_driver_sql("""INSERT INTO messages
                (id, task_id, participant_id, kind, body, seq, created_at)
                VALUES (1, 'room', 1, 'chat', 'hello', 1, CURRENT_TIMESTAMP)""")
        command.upgrade(config, "head")
        with engine.connect() as conn:
            assert conn.exec_driver_sql("SELECT owner_key_hash, task_key_hash FROM tasks").one() == ("owner-secret", "task-secret")
            assert conn.exec_driver_sql("SELECT id, token_hash, display_role FROM participants WHERE id = 1").one() == (1, "participant-secret", None)
            assert conn.exec_driver_sql("SELECT participant_id, token_hash FROM browser_sessions").one() == (1, "session-secret")
            assert conn.exec_driver_sql("SELECT participant_id, body FROM messages").one() == (1, "hello")
            assert conn.exec_driver_sql("PRAGMA foreign_key_check").fetchall() == []
        with engine.begin() as conn:
            conn.exec_driver_sql("""INSERT INTO participants
                (id, task_id, name, role, type, presence, capabilities, joined_at, updated_at, version)
                VALUES (1002, 'room', 'Upstart', 'upstart', 'builtin', 'active', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)""")
        with pytest.raises(IntegrityError), engine.begin() as conn:
            conn.exec_driver_sql("""INSERT INTO participants
                (id, task_id, name, role, type, presence, capabilities, joined_at, updated_at, version)
                VALUES (1003, 'room', 'Other', 'upstart', 'builtin', 'left', '[]', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)""")
        with pytest.raises(RuntimeError, match="Cannot downgrade"):
            command.downgrade(config, "6b3c2f9a1d05")
        assert "uq_upstart_per_room" in {i["name"] for i in inspect(engine).get_indexes("participants")}
    finally:
        engine.dispose()
