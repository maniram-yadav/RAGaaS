"""The contracts of `ITokenUsage` and `IUploadLock`."""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from datetime import UTC, datetime

import pytest
import redis.asyncio as redis

from app.domain.billing import QuotaCheckError
from app.domain.billing.quotas import ITokenUsage, IUploadLock
from app.infrastructure.quota.redis_quota import RedisTokenUsage, RedisUploadLock
from tests.contract.framework import Contract

ORG, OTHER_ORG = "org-1", "org-2"
JANUARY, FEBRUARY = datetime(2027, 1, 1, tzinfo=UTC), datetime(2027, 2, 1, tzinfo=UTC)


class TokenUsageContract(Contract, ABC):
    interface = ITokenUsage

    @pytest.fixture
    @abstractmethod
    def unreachable(self) -> ITokenUsage:
        """One that can't reach its counts."""

    async def test_counting(self, subject: ITokenUsage) -> None:
        assert await subject.get(ORG, JANUARY) is None
        await subject.add(ORG, JANUARY, 5)
        assert await subject.get(ORG, JANUARY) is None  # Not started.

        assert await subject.start(ORG, JANUARY, 100) == 100
        await asyncio.gather(*(subject.add(ORG, JANUARY, 2) for _ in range(50)))

        assert await subject.start(ORG, JANUARY, 7) == 200  # Started only once.
        assert await subject.get(ORG, JANUARY) == 200
        assert await subject.get(ORG, FEBRUARY) is None
        assert await subject.get(OTHER_ORG, JANUARY) is None

    async def test_an_unreachable_count_is_an_error(self, unreachable: ITokenUsage) -> None:
        for call in (
            unreachable.get(ORG, JANUARY),
            unreachable.start(ORG, JANUARY, 1),
            unreachable.add(ORG, JANUARY, 1),
        ):
            with pytest.raises(QuotaCheckError):
                await call


class UploadLockContract(Contract, ABC):
    interface = IUploadLock

    @pytest.fixture
    @abstractmethod
    def impatient(self) -> IUploadLock:
        """The same lock in another process, which hardly waits."""

    @pytest.fixture
    @abstractmethod
    def unreachable(self) -> IUploadLock:
        """One that can't be taken, because of a failure."""

    async def test_only_one_upload_of_an_org_at_a_time(
        self, subject: IUploadLock, impatient: IUploadLock
    ) -> None:
        async with subject.hold(ORG):
            async with impatient.hold(OTHER_ORG):
                pass
            with pytest.raises(QuotaCheckError):
                async with impatient.hold(ORG):
                    raise AssertionError("Two holders")

        async with impatient.hold(ORG):  # Released.
            pass

    async def test_others_wait_for_their_turn(self, subject: IUploadLock) -> None:
        inside = 0

        async def upload() -> None:
            nonlocal inside
            async with subject.hold(ORG):
                inside += 1
                assert inside == 1
                await asyncio.sleep(0.01)
                inside -= 1

        await asyncio.gather(*(upload() for _ in range(5)))

    async def test_an_error_releases_the_lock_and_is_passed_on(
        self, subject: IUploadLock, impatient: IUploadLock
    ) -> None:
        with pytest.raises(ZeroDivisionError):
            async with subject.hold(ORG):
                raise ZeroDivisionError

        async with impatient.hold(ORG):
            pass

    async def test_a_failure_is_an_error_when_entering(self, unreachable: IUploadLock) -> None:
        with pytest.raises(QuotaCheckError):
            async with unreachable.hold(ORG):
                raise AssertionError("Not locked")


class TestRedisTokenUsage(TokenUsageContract):
    implementation = RedisTokenUsage

    @pytest.fixture
    def subject(self, redis_client: redis.Redis) -> ITokenUsage:
        return RedisTokenUsage(redis_client)

    @pytest.fixture
    def unreachable(self, unreachable_redis: redis.Redis) -> ITokenUsage:
        return RedisTokenUsage(unreachable_redis)


class TestRedisUploadLock(UploadLockContract):
    implementation = RedisUploadLock

    @pytest.fixture
    def subject(self, redis_client: redis.Redis) -> IUploadLock:
        return RedisUploadLock(redis_client)

    @pytest.fixture
    def impatient(self, redis_client: redis.Redis) -> IUploadLock:
        return RedisUploadLock(redis_client, wait=0.1)

    @pytest.fixture
    def unreachable(self, unreachable_redis: redis.Redis) -> IUploadLock:
        return RedisUploadLock(unreachable_redis)
