"""Fixtures for the safety integration tests: a real Redis via `testcontainers`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest
import redis.asyncio as redis
from testcontainers.redis import RedisContainer


@pytest.fixture(scope="module")
def redis_container() -> Iterator[RedisContainer]:
    with RedisContainer() as container:
        yield container


@pytest.fixture
async def redis_client(redis_container: RedisContainer) -> AsyncIterator[redis.Redis]:
    """A client of an empty Redis, bound to the current test's event loop."""
    host = redis_container.get_container_host_ip()
    port = redis_container.get_exposed_port(6379)
    client = redis.from_url(f"redis://{host}:{port}/0", decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()
