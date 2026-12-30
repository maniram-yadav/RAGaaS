"""The rate limit in the real pipeline runner against a real Redis (STORY-041).

To let time pass without waiting, a test moves the timestamp of a bucket back.
"""

from __future__ import annotations

import asyncio
from collections import Counter
from uuid import UUID, uuid4

import redis.asyncio as redis

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.safety import MessageContext, RateLimitHandler, SafetyPipelineRunner
from app.infrastructure.rate_limit.redis_rate_limiter import RedisRateLimiter

PASSED = None
REJECTED = "rate_limited"


def _pipeline(client: redis.Redis, *, user: int, org: int = 1000) -> SafetyPipelineRunner:
    settings = Settings(
        _env_file=None, safety_rate_limit_rpm=user, safety_org_rate_limit_rpm=org
    )
    limiter = RedisRateLimiter(client, ConfigService(collection=None, settings=settings))
    return SafetyPipelineRunner([RateLimitHandler(limiter)])


async def _send(pipeline: SafetyPipelineRunner, user_id: UUID, org_id: str = "org-1") -> str | None:
    """Send a message and return the code of its rejection, if any."""
    result = await pipeline.run(MessageContext(org_id=org_id, user_id=user_id, text="Hello"))
    return result.rejection.code if result.rejection else PASSED


def _user_key(user_id: UUID, org_id: str = "org-1") -> str:
    return f"safety:rate_limit:{{{org_id}}}:user:{user_id}"


async def _let_time_pass(client: redis.Redis, key: str, seconds: float) -> None:
    await client.hincrby(key, "updated_ms", -int(seconds * 1000))


async def test_burst_within_the_limit_passes_and_beyond_it_is_rejected(
    redis_client: redis.Redis,
) -> None:
    """The acceptance criterion."""
    pipeline = _pipeline(redis_client, user=5)
    user_id = uuid4()

    codes = [await _send(pipeline, user_id) for _ in range(7)]

    assert codes == [PASSED] * 5 + [REJECTED] * 2


async def test_concurrent_messages_cannot_exceed_the_limit(redis_client: redis.Redis) -> None:
    # Two pipelines stand for two processes. At 5 per minute, a token takes 12 s to come back.
    pipelines = [_pipeline(redis_client, user=5) for _ in range(2)]
    user_id = uuid4()

    codes = await asyncio.gather(*(_send(pipelines[i % 2], user_id) for i in range(40)))

    assert Counter(codes) == {PASSED: 5, REJECTED: 35}


async def test_tokens_come_back_steadily(redis_client: redis.Redis) -> None:
    pipeline = _pipeline(redis_client, user=6)  # one token per 10 s
    user_id = uuid4()
    for _ in range(6):
        assert await _send(pipeline, user_id) is PASSED

    await _let_time_pass(redis_client, _user_key(user_id), 5)
    assert await _send(pipeline, user_id) == REJECTED

    await _let_time_pass(redis_client, _user_key(user_id), 16)
    assert [await _send(pipeline, user_id) for _ in range(3)] == [PASSED, PASSED, REJECTED]


async def test_a_bucket_never_holds_more_than_the_limit(redis_client: redis.Redis) -> None:
    pipeline = _pipeline(redis_client, user=3)
    user_id = uuid4()
    await _send(pipeline, user_id)

    await _let_time_pass(redis_client, _user_key(user_id), 3600)

    assert [await _send(pipeline, user_id) for _ in range(4)] == [PASSED] * 3 + [REJECTED]


async def test_users_have_separate_limits_also_in_different_orgs(
    redis_client: redis.Redis,
) -> None:
    pipeline = _pipeline(redis_client, user=1)
    user_id = uuid4()
    assert await _send(pipeline, user_id) is PASSED
    assert await _send(pipeline, user_id) == REJECTED

    assert await _send(pipeline, uuid4()) is PASSED
    assert await _send(pipeline, user_id, "org-2") is PASSED


async def test_users_of_an_org_share_its_limit(redis_client: redis.Redis) -> None:
    pipeline = _pipeline(redis_client, user=2, org=3)
    first, second = uuid4(), uuid4()

    assert [await _send(pipeline, first) for _ in range(2)] == [PASSED] * 2
    assert [await _send(pipeline, second) for _ in range(2)] == [PASSED, REJECTED]
    assert await _send(pipeline, uuid4(), "org-2") is PASSED


async def test_rejected_message_uses_up_neither_limit(redis_client: redis.Redis) -> None:
    pipeline = _pipeline(redis_client, user=2, org=3)
    first, second = uuid4(), uuid4()

    # The user's own limit rejects the last three, so the org keeps its third token.
    assert [await _send(pipeline, first) for _ in range(5)] == [PASSED] * 2 + [REJECTED] * 3
    assert await _send(pipeline, second) is PASSED

    # Now the org's limit rejects, and the second user keeps their token.
    assert await _send(pipeline, second) == REJECTED
    assert float((await redis_client.hget(_user_key(second), "tokens")) or 0) == 1


async def test_changed_limit_applies_to_existing_buckets(redis_client: redis.Redis) -> None:
    user_id = uuid4()
    assert await _send(_pipeline(redis_client, user=100), user_id) is PASSED

    lowered = _pipeline(redis_client, user=2)

    assert [await _send(lowered, user_id) for _ in range(3)] == [PASSED, PASSED, REJECTED]


async def test_buckets_expire_once_they_would_be_full(redis_client: redis.Redis) -> None:
    pipeline = _pipeline(redis_client, user=1)
    await _send(pipeline, uuid4())

    keys = await redis_client.keys("*")

    assert len(keys) == 2
    for key in keys:
        assert 55_000 < await redis_client.pttl(key) <= 60_000
