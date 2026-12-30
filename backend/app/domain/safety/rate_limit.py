"""The rate-limit check of the safety pipeline (STORY-041).

`RateLimitHandler` asks an `IRateLimiter` whether the sender may send another
message now. The Redis implementation is in `app.infrastructure.rate_limit`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from enum import StrEnum
from uuid import UUID

from app.domain.safety.pipeline import MessageContext, PipelineHandler, Rejection

logger = logging.getLogger(__name__)


class RateLimiterError(Exception):
    """Raised when an `IRateLimiter` is misconfigured or can't check a limit.

    The message is safe to log.
    """


class ExhaustedLimit(StrEnum):
    """Which limit refuses a message."""

    USER = "user"
    ORG = "org"


_REJECTIONS = {
    ExhaustedLimit.USER: Rejection(
        "rate_limited", "You're sending messages too quickly. Please wait a moment and try again."
    ),
    ExhaustedLimit.ORG: Rejection(
        "rate_limited",
        "Your organization is sending messages too quickly. Please wait a moment and try again.",
    ),
}


class IRateLimiter(ABC):
    """Limits how often a user, and all users of an org together, may send a message."""

    @abstractmethod
    async def acquire(self, org_id: str, user_id: UUID) -> ExhaustedLimit | None:
        """Count one message against both limits, or return the one that is used up.

        A refused message counts against neither. This must also be exact when
        messages arrive at the same time, in different processes.

        Raises:
            RateLimiterError: if the limits could not be checked, also because
                of a timeout.
        """


class RateLimitHandler(PipelineHandler):
    """Rejects a message if its user or org has sent too many recently."""

    def __init__(self, limiter: IRateLimiter) -> None:
        """Set the limiter, which knows the limits."""
        self._limiter = limiter

    async def handle(self, context: MessageContext) -> MessageContext:
        """Reject the message with `rate_limited` if a limit is used up.

        An error of the limiter is passed on, which stops the message.
        """
        exhausted = await self._limiter.acquire(context.org_id, context.user_id)
        if exhausted is not None:
            logger.info("The rate limit per %s is used up", exhausted.value)
            context.rejection = _REJECTIONS[exhausted]
        return context
