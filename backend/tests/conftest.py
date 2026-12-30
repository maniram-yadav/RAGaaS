"""Fixtures shared by the whole backend test suite."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest


@pytest.fixture(autouse=True)
def _restored_root_log_level() -> Iterator[None]:
    """Undo any change a test makes to the root logger's level.

    An embedded Celery worker (`start_worker`) sets it to ERROR and leaves it
    there, which hides warnings from every later `caplog` test in the process.
    """
    root = logging.getLogger()
    level = root.level
    yield
    root.setLevel(level)
