"""Run Alembic migrations during application startup."""

from __future__ import annotations

import logging
from pathlib import Path

from alembic import command
from alembic.config import Config

from .config import get_settings

logger = logging.getLogger("bazaar.migrations")

ROOT = Path(__file__).resolve().parent.parent


def run_migrations() -> None:
    settings = get_settings()
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.attributes["database_url"] = settings.database_url
    logger.info("applying database migrations")
    command.upgrade(config, "head")
