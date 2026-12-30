"""Unit tests for `run_async` (STORY-015)."""

from __future__ import annotations

import asyncio

import pytest

from app.workers.async_bridge import run_async


async def _current_loop() -> asyncio.AbstractEventLoop:
    return asyncio.get_running_loop()


def test_every_call_shares_one_loop_so_pooled_connections_stay_usable() -> None:
    first = run_async(_current_loop())

    assert run_async(_current_loop()) is first
    assert not first.is_closed()


def test_exceptions_reach_the_caller() -> None:
    async def _fail() -> None:
        raise ValueError("boom")

    with pytest.raises(ValueError, match="boom"):
        run_async(_fail())
