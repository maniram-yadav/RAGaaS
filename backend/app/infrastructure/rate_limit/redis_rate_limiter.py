"""`RedisRateLimiter` — `IRateLimiter` as token buckets in Redis (STORY-041).

A bucket holds up to one minute's worth of messages and refills steadily. Each
message takes a token from the bucket of its user and from that of its org.
"""

from __future__ import annotations

import asyncio
from typing import Any
from uuid import UUID

import redis.asyncio as redis
from redis.exceptions import RedisError

from app.core.config import ConfigService
from app.domain.safety.rate_limit import ExhaustedLimit, IRateLimiter, RateLimiterError

_KEY_PREFIX = "safety:rate_limit:"

#: Seconds the check may take. The Redis client has no time limit of its own.
_TIMEOUT = 2.0

#: KEYS are the buckets and ARGV their limits per minute. Takes one token from
#: every bucket and returns 0, or takes none and returns the index of the first
#: empty bucket. Redis runs a script without interruption, so concurrent
#: messages can't take the same token, and all processes share Redis's clock.
#: A bucket is full after a minute without messages, which is the same as no
#: bucket, so its key expires then.
_TAKE_TOKENS = """
local time = redis.call('TIME')
local now = time[1] * 1000 + math.floor(time[2] / 1000)
local tokens = {}
for i, key in ipairs(KEYS) do
    local limit = tonumber(ARGV[i])
    local bucket = redis.call('HMGET', key, 'tokens', 'updated_ms')
    local left = tonumber(bucket[1]) or limit
    local elapsed = math.max(0, now - (tonumber(bucket[2]) or now))
    tokens[i] = math.min(limit, left + elapsed * limit / 60000)
    if tokens[i] < 1 then
        return i
    end
end
for i, key in ipairs(KEYS) do
    redis.call('HSET', key, 'tokens', tokens[i] - 1, 'updated_ms', now)
    redis.call('PEXPIRE', key, 60000)
end
return 0
"""

#: What the script's result means, in the order of its keys.
_EXHAUSTED = (None, ExhaustedLimit.USER, ExhaustedLimit.ORG)


class RedisRateLimiter(IRateLimiter):
    """Enforces the limits in `system_config.safety.rate_limit`."""

    def __init__(
        self, client: redis.Redis, config_service: ConfigService, timeout: float = _TIMEOUT
    ) -> None:
        """Create the limiter.

        Args:
            client: Redis client, normally the shared one of `get_redis_client`.
            config_service: Asked for the limits at every message, so that a
                change applies without a restart.
            timeout: Seconds after which a check fails.
        """
        self._config_service = config_service
        self._timeout = timeout
        self._take_tokens = client.register_script(_TAKE_TOKENS)

    async def acquire(self, org_id: str, user_id: UUID) -> ExhaustedLimit | None:
        """See `IRateLimiter.acquire`. The user's limit is reported if both are used up."""
        limits = await self._limits()
        # The braces put both keys on the same node of a Redis Cluster, which
        # a script needs.
        prefix = f"{_KEY_PREFIX}{{{org_id}}}:"
        try:
            async with asyncio.timeout(self._timeout):
                result = await self._take_tokens(
                    keys=[f"{prefix}user:{user_id}", f"{prefix}org"], args=limits
                )
        except (RedisError, TimeoutError) as exc:
            raise RateLimiterError(
                f"The rate limit could not be checked ({type(exc).__name__})"
            ) from exc
        return _EXHAUSTED[int(result)]

    async def _limits(self) -> list[int]:
        """The limits per user and per org, in the order of the script's keys."""
        # A Mongo section replaces the defaults wholesale, so a `safety` document
        # that omits some keys needs them filled back in.
        configured = await self._config_service.get("safety")
        section = {
            **self._config_service.default_section("safety")["rate_limit"],
            **configured.get("rate_limit", {}),
        }
        return [
            _valid_limit(section, "requests_per_minute"),
            _valid_limit(section, "org_requests_per_minute"),
        ]


def _valid_limit(section: dict[str, Any], key: str) -> int:
    value = section[key]
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        raise RateLimiterError(f"safety.rate_limit.{key} must be a whole number of at least 1")
    return value
