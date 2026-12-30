"""Unit tests for `ContentModerationHandler` (STORY-040)."""

from __future__ import annotations

import logging
from uuid import uuid4

import pytest

from app.domain.safety import (
    ContentModerationHandler,
    IModerationProvider,
    MessageContext,
    ModerationProviderError,
    ModerationResult,
    PipelineHandler,
    SafetyPipelineRunner,
)

TEXT = "Some text nobody else should see"


class FakeProvider(IModerationProvider):
    """Gives a fixed answer, or raises it, and records the texts it was asked about."""

    def __init__(self, answer: ModerationResult | Exception) -> None:
        self.texts: list[str] = []
        self._answer = answer

    async def check(self, text: str) -> ModerationResult:
        self.texts.append(text)
        if isinstance(self._answer, Exception):
            raise self._answer
        return self._answer


class LaterHandler(PipelineHandler):
    """Stands for everything after moderation; records what reaches it."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def handle(self, context: MessageContext) -> MessageContext:
        self.texts.append(context.text)
        return context


def _context(text: str = TEXT) -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=text)


@pytest.mark.parametrize("categories", [("violence",), ("hate", "hate/threatening")])
async def test_blocked_category_makes_the_pipeline_reject_the_message(
    categories: tuple[str, ...],
) -> None:
    """The acceptance criterion."""
    provider = FakeProvider(ModerationResult(categories))
    later = LaterHandler()

    result = await SafetyPipelineRunner([ContentModerationHandler(provider), later]).run(_context())

    assert result.rejection is not None
    assert result.rejection.code == "content_blocked"
    assert provider.texts == [TEXT]
    assert later.texts == []


async def test_allowed_message_goes_on_unchanged() -> None:
    later = LaterHandler()
    handler = ContentModerationHandler(FakeProvider(ModerationResult()))

    result = await SafetyPipelineRunner([handler, later]).run(_context())

    assert result.rejection is None
    assert result.text == TEXT
    assert later.texts == [TEXT]


async def test_failed_check_stops_the_message() -> None:
    later = LaterHandler()
    handler = ContentModerationHandler(FakeProvider(ModerationProviderError("timed out")))
    context = _context()

    with pytest.raises(ModerationProviderError, match="timed out"):
        await SafetyPipelineRunner([handler, later]).run(context)

    assert later.texts == []


async def test_categories_are_logged_but_not_the_text_nor_shown_to_the_user(
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    handler = ContentModerationHandler(FakeProvider(ModerationResult(("hate", "violence"))))

    result = await SafetyPipelineRunner([handler]).run(_context())

    assert "hate, violence" in caplog.text
    assert TEXT not in caplog.text
    assert result.rejection is not None
    assert "hate" not in result.rejection.message
    assert TEXT not in result.rejection.message
