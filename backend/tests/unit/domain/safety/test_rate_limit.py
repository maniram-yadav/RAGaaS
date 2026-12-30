"""Unit tests for `RateLimitHandler` (STORY-041)."""

from __future__ import annotations

import logging
from uuid import UUID, uuid4

import pytest

from app.domain.safety import (
    ExhaustedLimit,
    IRateLimiter,
    MessageContext,
    PipelineHandler,
    RateLimiterError,
    RateLimitHandler,
    SafetyPipelineRunner,
)

TEXT = "Some text nobody else should see"


class FakeLimiter(IRateLimiter):
    """Gives a fixed answer, or raises it, and records who it was asked about."""

    def __init__(self, answer: ExhaustedLimit | Exception | None) -> None:
        self.calls: list[tuple[str, UUID]] = []
        self._answer = answer

    async def acquire(self, org_id: str, user_id: UUID) -> ExhaustedLimit | None:
        self.calls.append((org_id, user_id))
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


class LaterHandler(PipelineHandler):
    """Stands for everything after the rate limit; records what reaches it."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def handle(self, context: MessageContext) -> MessageContext:
        self.texts.append(context.text)
        return context


def _context() -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=TEXT)


async def test_message_within_the_limits_goes_on_unchanged() -> None:
    limiter = FakeLimiter(None)
    later = LaterHandler()
    context = _context()

    result = await SafetyPipelineRunner([RateLimitHandler(limiter), later]).run(context)

    assert result.rejection is None
    assert later.texts == [TEXT]
    assert limiter.calls == [("org-1", context.user_id)]


@pytest.mark.parametrize(
    ("exhausted", "who"),
    [(ExhaustedLimit.USER, "You're "), (ExhaustedLimit.ORG, "Your organization ")],
)
async def test_used_up_limit_makes_the_pipeline_reject_the_message(
    exhausted: ExhaustedLimit, who: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    later = LaterHandler()
    handler = RateLimitHandler(FakeLimiter(exhausted))

    result = await SafetyPipelineRunner([handler, later]).run(_context())

    assert result.rejection is not None
    assert result.rejection.code == "rate_limited"
    assert result.rejection.message.startswith(who)
    assert later.texts == []
    assert f"per {exhausted.value}" in caplog.text
    assert TEXT not in caplog.text


async def test_failed_check_stops_the_message() -> None:
    later = LaterHandler()
    handler = RateLimitHandler(FakeLimiter(RateLimiterError("no Redis")))

    with pytest.raises(RateLimiterError, match="no Redis"):
        await SafetyPipelineRunner([handler, later]).run(_context())

    assert later.texts == []
