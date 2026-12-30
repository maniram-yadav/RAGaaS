"""Running migrations in-process must not silence the application's loggers."""

from __future__ import annotations

import io
import logging
from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config

import app

BACKEND_ROOT = Path(app.__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_ROOT / "app/infrastructure/db/postgres/migrations"


@pytest.fixture
def restored_root_logger() -> Iterator[None]:
    """Alembic's logging config replaces the root handlers; put them back."""
    root = logging.getLogger()
    handlers, level = root.handlers[:], root.level
    yield
    root.handlers[:] = handlers
    root.setLevel(level)


@pytest.mark.usefixtures("restored_root_logger")
def test_running_migrations_keeps_existing_loggers_enabled() -> None:
    logger = logging.getLogger("app.test_migration_logging")
    config = Config(str(BACKEND_ROOT / "alembic.ini"), output_buffer=io.StringIO())
    config.set_main_option("script_location", str(MIGRATIONS_DIR))

    command.upgrade(config, "head", sql=True)  # offline: runs env.py without a database

    assert not logger.disabled
