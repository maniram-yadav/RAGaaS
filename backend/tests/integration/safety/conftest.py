"""Fixtures for the safety integration tests: a real Redis via `testcontainers`."""

from __future__ import annotations

from collections.abc import AsyncIterator, Iterator

import pytest
import redis.asyncio as redis
from testcontainers.redis import RedisContainer

from tests.services import redis_server, redis_url_of


@pytest.fixture(scope="module")
def redis_container() -> Iterator[RedisContainer]:
    with redis_server() as container:
        yield container


@pytest.fixture
async def redis_client(redis_container: RedisContainer) -> AsyncIterator[redis.Redis]:
    """A client of an empty Redis, bound to the current test's event loop."""
    client = redis.from_url(redis_url_of(redis_container), decode_responses=True)
    await client.flushdb()
    try:
        yield client
    finally:
        await client.aclose()
