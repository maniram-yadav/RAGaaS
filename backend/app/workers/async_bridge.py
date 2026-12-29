"""Runs async code from synchronous Celery tasks (STORY-015).

Everything a task needs (repositories, storage, `ConfigService`) is async, and
the process-wide asyncpg pool and Motor client stay bound to the event loop
that first used them. A fresh `asyncio.run()` per task would therefore break
from the second task on, so each worker process keeps one long-lived loop on a
background thread. It starts lazily, i.e. after any fork.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Coroutine
from functools import lru_cache
from typing import Any, TypeVar

T = TypeVar("T")

_start_lock = threading.Lock()


@lru_cache
def _start_loop() -> asyncio.AbstractEventLoop:
    loop = asyncio.new_event_loop()
    threading.Thread(target=loop.run_forever, name="worker-async-bridge", daemon=True).start()
    return loop


def run_async(coroutine: Coroutine[Any, Any, T]) -> T:
    """Run `coroutine` on the worker's event loop and block for its result.

    Must not be called from a coroutine already running on that same loop.
    """
    with _start_lock:
        loop = _start_loop()
    return asyncio.run_coroutine_threadsafe(coroutine, loop).result()
