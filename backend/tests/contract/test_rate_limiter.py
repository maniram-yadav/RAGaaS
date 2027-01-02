"""The contract of `IRateLimiter`. That tokens come back is tested per implementation."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from collections import Counter
from collections.abc import Callable
from uuid import uuid4

import pytest
import redis.asyncio as redis

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.safety.rate_limit import ExhaustedLimit, IRateLimiter, RateLimiterError
from app.infrastructure.rate_limit.redis_rate_limiter import RedisRateLimiter
from tests.contract.framework import Contract

USER, ORG = ExhaustedLimit.USER, ExhaustedLimit.ORG

#: Creates a limiter with the limits per minute of a user and of an org. All of them share
#: their counts, like those of several processes.
Limiters = Callable[[int, int], IRateLimiter]


class RateLimiterContract(Contract, ABC):
    interface = IRateLimiter

    @pytest.fixture
    @abstractmethod
    def limiters(self) -> Limiters: ...

    @pytest.fixture
    @abstractmethod
    def unreachable(self) -> IRateLimiter:
        """A limiter that can't reach its counts."""

    @pytest.fixture
    def subject(self, limiters: Limiters) -> IRateLimiter:
        return limiters(3, 1000)

    async def test_a_user_can_send_up_to_the_limit(self, subject: IRateLimiter) -> None:
        user = uuid4()

        assert [await subject.acquire("org-1", user) for _ in range(5)] == [None] * 3 + [USER] * 2

    async def test_users_dont_share_their_limit(self, subject: IRateLimiter) -> None:
        user = uuid4()
        for _ in range(4):
            last = await subject.acquire("org-1", user)
        assert last is USER

        assert await subject.acquire("org-1", uuid4()) is None
        assert await subject.acquire("org-2", user) is None

    async def test_the_users_of_an_org_share_its_limit(self, limiters: Limiters) -> None:
        limiter = limiters(2, 3)
        first, second = uuid4(), uuid4()

        assert [await limiter.acquire("org-1", first) for _ in range(2)] == [None] * 2
        assert [await limiter.acquire("org-1", second) for _ in range(2)] == [None, ORG]
        assert await limiter.acquire("org-2", uuid4()) is None

    async def test_a_message_refused_for_its_user_is_free_for_the_org(
        self, limiters: Limiters
    ) -> None:
        limiter = limiters(1, 2)
        user = uuid4()

        assert [await limiter.acquire("org-1", user) for _ in range(4)] == [None] + [USER] * 3
        assert await limiter.acquire("org-1", uuid4()) is None

    async def test_simultaneous_messages_cannot_exceed_the_limit(self, limiters: Limiters) -> None:
        processes = [limiters(5, 1000) for _ in range(2)]
        user = uuid4()

        results = await asyncio.gather(
            *(processes[n % 2].acquire("org-1", user) for n in range(40))
        )

        assert Counter(results) == {None: 5, USER: 35}

    async def test_an_impossible_check_is_an_error(self, unreachable: IRateLimiter) -> None:
        with pytest.raises(RateLimiterError):
            await unreachable.acquire("org-1", uuid4())


class TestRedisRateLimiter(RateLimiterContract):
    implementation = RedisRateLimiter

    @pytest.fixture
    def limiters(self, redis_client: redis.Redis) -> Limiters:
        return lambda user, org: _redis_rate_limiter(redis_client, user, org)

    @pytest.fixture
    def unreachable(self, unreachable_redis: redis.Redis) -> IRateLimiter:
        return _redis_rate_limiter(unreachable_redis, 1, 1)


def _redis_rate_limiter(client: redis.Redis, user: int, org: int) -> RedisRateLimiter:
    settings = Settings(_env_file=None, safety_rate_limit_rpm=user, safety_org_rate_limit_rpm=org)
    return RedisRateLimiter(client, ConfigService(collection=None, settings=settings))
