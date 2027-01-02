"""`ITokenUsage` and `IUploadLock` in Redis (STORY-056).

They use the same Redis client as the rate limiter, but not its token buckets: those
refill steadily, while a quota is used up until the next month.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime

import redis.asyncio as redis
from redis.exceptions import RedisError

from app.domain.billing.errors import QuotaCheckError
from app.domain.billing.quotas import ITokenUsage, IUploadLock

logger = logging.getLogger(__name__)

#: Seconds an operation may take. The Redis client has no time limit of its own.
_TIMEOUT = 2.0

#: Longer than any month, so that a count outlives the month it is for.
_COUNT_TTL_SECONDS = 40 * 86_400

#: Seconds an upload waits for the others of its organization.
_LOCK_WAIT = 10.0
#: Seconds after which the lock of a process that died is released.
_LOCK_TTL = 30.0

_ADD_IF_STARTED = """
if redis.call('EXISTS', KEYS[1]) == 1 then
    redis.call('INCRBY', KEYS[1], ARGV[1])
end
"""


@asynccontextmanager
async def _checked(seconds: float) -> AsyncIterator[None]:
    """Turn a failure of Redis, or taking longer than `seconds`, into a `QuotaCheckError`."""
    try:
        async with asyncio.timeout(seconds):
            yield
    except (RedisError, TimeoutError) as exc:
        raise QuotaCheckError(f"Redis failed ({type(exc).__name__})") from exc


class RedisTokenUsage(ITokenUsage):
    """One number per organization and month."""

    def __init__(self, client: redis.Redis, timeout: float = _TIMEOUT) -> None:
        """Create it with a client that decodes responses, normally `get_redis_client`'s."""
        self._client = client
        self._timeout = timeout
        self._add_if_started = client.register_script(_ADD_IF_STARTED)

    async def get(self, org_id: str, month: datetime) -> int | None:
        """See `ITokenUsage.get`."""
        async with _checked(self._timeout):
            count = await self._client.get(_count_key(org_id, month))
        return None if count is None else int(count)

    async def start(self, org_id: str, month: datetime, tokens: int) -> int:
        """See `ITokenUsage.start`."""
        key = _count_key(org_id, month)
        async with _checked(self._timeout):
            await self._client.set(key, tokens, nx=True, ex=_COUNT_TTL_SECONDS)
            count = await self._client.get(key)
        return tokens if count is None else int(count)

    async def add(self, org_id: str, month: datetime, tokens: int) -> None:
        """See `ITokenUsage.add`."""
        async with _checked(self._timeout):
            await self._add_if_started(keys=[_count_key(org_id, month)], args=[tokens])


class RedisUploadLock(IUploadLock):
    """A lock per organization, which expires if its holder dies."""

    def __init__(self, client: redis.Redis, wait: float = _LOCK_WAIT) -> None:
        """Create it. `wait` is how many seconds to wait for the other uploads."""
        self._client = client
        self._wait = wait

    @asynccontextmanager
    async def hold(self, org_id: str) -> AsyncGenerator[None, None]:
        """See `IUploadLock.hold`."""
        lock = self._client.lock(
            f"billing:upload_lock:{{{org_id}}}",
            timeout=_LOCK_TTL,
            sleep=0.05,
            blocking_timeout=self._wait,
        )
        async with _checked(self._wait + _TIMEOUT):
            acquired = await lock.acquire()
        if not acquired:
            raise QuotaCheckError("Other uploads of the organization took too long")
        try:
            yield
        finally:
            try:
                async with _checked(_TIMEOUT):
                    await lock.release()
            except QuotaCheckError as exc:
                # The upload itself is done, and the lock expires.
                logger.warning("An upload lock was not released: %s", exc)


def _count_key(org_id: str, month: datetime) -> str:
    return f"billing:tokens:{{{org_id}}}:{month:%Y-%m}"
