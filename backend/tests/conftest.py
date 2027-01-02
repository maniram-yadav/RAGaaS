"""Fixtures shared by the whole backend test suite."""

from __future__ import annotations

import logging
from collections.abc import Iterator

import pytest

from tests.require_services import RequireServices, add_option


def pytest_addoption(parser: pytest.Parser) -> None:
    add_option(parser)


def pytest_configure(config: pytest.Config) -> None:
    if config.getoption("--require-services"):
        config.pluginmanager.register(RequireServices())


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
