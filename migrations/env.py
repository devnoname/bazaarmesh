"""Alembic environment for bazaar mesh."""

from __future__ import annotations

from logging.config import fileConfig
from pathlib import Path
import sys

from alembic import context
from sqlalchemy import engine_from_config, pool

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from bazaar_mesh import models  # noqa: E402
from bazaar_mesh.config import get_settings  # noqa: E402
from bazaar_mesh.db import make_engine  # noqa: E402

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name, disable_existing_loggers=False)

target_metadata = models.Base.metadata


def _url() -> str:
    override = config.get_main_option("sqlalchemy.url", None)
    configured = config.attributes.get("database_url")
    if configured:
        return str(configured)
    settings = get_settings()
    if settings.database_url:
        return settings.database_url
    return override or "sqlite:///./bazaar.db"


def run_migrations_offline() -> None:
    context.configure(
        url=_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        render_as_batch=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    url = _url()
    if url.startswith("sqlite"):
        connectable = make_engine(
            get_settings().__class__(database_url=url, secret_pepper="migration")
        )
    else:
        section = config.get_section(config.config_ini_section) or {}
        section["sqlalchemy.url"] = url
        connectable = engine_from_config(
            section, prefix="sqlalchemy.", poolclass=pool.NullPool
        )
    with connectable.connect() as connection:
        # SQLite batch migrations rebuild referenced tables. Disable enforcement before
        # the migration transaction to prevent DROP TABLE from cascading to child rows.
        sqlite = connection.dialect.name == "sqlite"
        if sqlite:
            connection.exec_driver_sql("PRAGMA foreign_keys=OFF")
            connection.commit()
        try:
            if sqlite:
                # sqlite3's legacy transaction mode does not BEGIN for DDL. Explicitly
                # start one so a failed migration or foreign-key check rolls back DDL too.
                connection.exec_driver_sql("BEGIN")
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
                render_as_batch=True,
            )
            with context.begin_transaction():
                context.run_migrations()
            if sqlite:
                violations = connection.exec_driver_sql("PRAGMA foreign_key_check").fetchall()
                if violations:
                    raise RuntimeError(f"Foreign key violations after migration: {violations}")
                connection.commit()
        finally:
            if sqlite:
                connection.rollback()
                connection.exec_driver_sql("PRAGMA foreign_keys=ON")
                connection.commit()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
