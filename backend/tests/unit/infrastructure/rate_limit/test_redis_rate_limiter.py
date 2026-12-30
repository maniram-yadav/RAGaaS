"""`RedisRateLimiter` without a Redis: configuration and outages.

The buckets themselves are tested against a real Redis in
`tests/integration/safety/test_rate_limit.py`.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from uuid import uuid4

import pytest
import redis.asyncio as redis

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.safety import RateLimiterError
from app.infrastructure.rate_limit.redis_rate_limiter import RedisRateLimiter


class _FakeCollection:
    def __init__(self, safety: dict[str, Any]) -> None:
        self._document = {"safety": safety}

    async def find_one(self, _filter: dict[str, Any], /) -> dict[str, Any]:
        return self._document

    async def update_one(self, *_args: Any, **_kwargs: Any) -> None:
        raise NotImplementedError


class _FakeRedis:
    """Records the arguments of the script and lets every message pass."""

    def __init__(self) -> None:
        self.keys: list[str] = []
        self.limits: list[int] = []

    def register_script(self, _script: str) -> Any:
        async def run(keys: list[str], args: list[int]) -> int:
            self.keys, self.limits = keys, args
            return 0

        return run


def _config(safety: dict[str, Any] | None = None, **overrides: Any) -> ConfigService:
    collection = None if safety is None else _FakeCollection(safety)
    return ConfigService(collection=collection, settings=Settings(_env_file=None, **overrides))


@pytest.mark.parametrize(
    ("safety", "expected"),
    [
        (None, [7, 70]),
        ({"max_message_length": 100}, [7, 70]),
        ({"rate_limit": {"requests_per_minute": 5}}, [5, 70]),
        ({"rate_limit": {"requests_per_minute": 5, "org_requests_per_minute": 50}}, [5, 50]),
    ],
)
async def test_limits_come_from_the_config_with_defaults_for_missing_keys(
    safety: dict[str, Any] | None, expected: list[int]
) -> None:
    client = _FakeRedis()
    config = _config(safety, safety_rate_limit_rpm=7, safety_org_rate_limit_rpm=70)
    user_id = uuid4()

    assert await RedisRateLimiter(client, config).acquire("org-1", user_id) is None  # type: ignore[arg-type]

    assert client.limits == expected
    assert client.keys == [
        f"safety:rate_limit:{{org-1}}:user:{user_id}",
        "safety:rate_limit:{org-1}:org",
    ]


@pytest.mark.parametrize("key", ["requests_per_minute", "org_requests_per_minute"])
@pytest.mark.parametrize("value", [0, -1, 1.5, True, "60", None])
async def test_invalid_limit_is_an_error_that_names_the_key(key: str, value: Any) -> None:
    limiter = RedisRateLimiter(_FakeRedis(), _config({"rate_limit": {key: value}}))  # type: ignore[arg-type]

    with pytest.raises(RateLimiterError, match=rf"safety\.rate_limit\.{key} "):
        await limiter.acquire("org-1", uuid4())


@pytest.fixture
async def silent_server_port() -> AsyncIterator[int]:
    """The port of a server that accepts connections but never answers."""
    writers: list[asyncio.StreamWriter] = []

    async def accept(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writers.append(writer)

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    yield server.sockets[0].getsockname()[1]
    server.close()
    for writer in writers:
        writer.close()


async def test_unanswered_check_fails_after_the_timeout(silent_server_port: int) -> None:
    client = redis.from_url(f"redis://127.0.0.1:{silent_server_port}/0")
    limiter = RedisRateLimiter(client, _config(), timeout=0.1)

    async with asyncio.timeout(5):
        with pytest.raises(RateLimiterError, match="TimeoutError"):
            await limiter.acquire("org-1", uuid4())

    await client.aclose()


async def test_unreachable_redis_is_an_error(unused_tcp_port: int) -> None:
    client = redis.from_url(f"redis://127.0.0.1:{unused_tcp_port}/0")

    with pytest.raises(RateLimiterError, match="could not be checked"):
        await RedisRateLimiter(client, _config()).acquire("org-1", uuid4())

    await client.aclose()
