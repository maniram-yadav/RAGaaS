"""`RedisTokenUsage` and `RedisUploadLock` against a real Redis (STORY-056).

More tests of both are in `tests/contract/test_quotas.py`.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from uuid import uuid4

import pytest
import redis.asyncio as redis

from app.domain.billing import QuotaCheckError
from app.infrastructure.quota.redis_quota import RedisTokenUsage, RedisUploadLock

JANUARY = datetime(2027, 1, 1, tzinfo=UTC)


@pytest.fixture
async def redis_client(redis_url: str) -> AsyncIterator[redis.Redis]:
    """Bound to the current test's event loop."""
    client = redis.from_url(redis_url, decode_responses=True)
    try:
        yield client
    finally:
        await client.aclose()


@pytest.fixture
def org_id() -> str:
    return f"org-{uuid4()}"


async def test_a_count_outlives_its_month_but_not_by_much(
    redis_client: redis.Redis, org_id: str
) -> None:
    usage = RedisTokenUsage(redis_client)
    await usage.start(org_id, JANUARY, 1)
    await usage.add(org_id, JANUARY, 1)

    days = await redis_client.ttl(f"billing:tokens:{{{org_id}}}:2027-01") / 86_400

    assert 31 < days <= 40


async def test_the_lock_is_exclusive_per_organization(
    redis_client: redis.Redis, org_id: str
) -> None:
    lock, other_process = RedisUploadLock(redis_client), RedisUploadLock(redis_client, wait=0.1)

    async with lock.hold(org_id):
        async with other_process.hold("another-org"):
            pass
        with pytest.raises(QuotaCheckError, match="too long"):
            async with other_process.hold(org_id):
                raise AssertionError("Two holders")

    async with other_process.hold(org_id):  # Released.
        pass


async def test_a_lock_that_expired_does_not_fail_the_upload(
    redis_client: redis.Redis, org_id: str, caplog: pytest.LogCaptureFixture
) -> None:
    async with RedisUploadLock(redis_client).hold(org_id):
        await redis_client.delete(f"billing:upload_lock:{{{org_id}}}")

    assert "not released" in caplog.text


async def test_an_unreachable_redis_is_a_failed_check() -> None:
    client = redis.from_url("redis://127.0.0.1:1/0", decode_responses=True)
    usage = RedisTokenUsage(client)

    for call in (
        usage.get("org", JANUARY),
        usage.start("org", JANUARY, 1),
        usage.add("org", JANUARY, 1),
        RedisUploadLock(client).hold("org").__aenter__(),
    ):
        with pytest.raises(QuotaCheckError, match="Redis failed"):
            await call
