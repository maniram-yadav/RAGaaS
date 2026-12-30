"""Unit tests for `SafetyPipelineRunner`, with fake handlers (STORY-035)."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from uuid import uuid4

import pytest

from app.domain.safety import MessageContext, PipelineHandler, Rejection, SafetyPipelineRunner

REJECTION = Rejection("fake_code", "Not allowed.")


class Append(PipelineHandler):
    """Appends its mark to the text, so that the text shows who ran, in order."""

    def __init__(self, mark: str) -> None:
        self._mark = mark

    async def handle(self, context: MessageContext) -> MessageContext:
        await asyncio.sleep(0)
        context.text += self._mark
        return context


class ReplaceContext(PipelineHandler):
    """Returns a new context instead of changing the one it was given."""

    async def handle(self, context: MessageContext) -> MessageContext:
        return replace(context, text=context.text.upper(), intent="chitchat")


class Reject(PipelineHandler):
    async def handle(self, context: MessageContext) -> MessageContext:
        context.rejection = REJECTION
        return context


class Fail(PipelineHandler):
    async def handle(self, context: MessageContext) -> MessageContext:
        raise ConnectionError("moderation is down")


def message(text: str = "") -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=text)


@pytest.mark.parametrize("marks", ["abc", "cab"])
async def test_handlers_run_in_the_order_of_the_list(marks: str) -> None:
    result = await SafetyPipelineRunner([Append(mark) for mark in marks]).run(message())

    assert result.text == marks
    assert result.rejection is None


async def test_each_handler_gets_the_context_the_previous_one_returned() -> None:
    result = await SafetyPipelineRunner([Append("a"), ReplaceContext(), Append("b")]).run(message())

    assert result.text == "Ab"
    assert result.intent == "chitchat"


@pytest.mark.parametrize(
    ("handlers", "text"),
    [
        ([Reject(), Append("a"), Append("b")], ""),
        ([Append("a"), Reject(), Append("b")], "a"),
        ([Append("a"), Append("b"), Reject()], "ab"),
    ],
    ids=["first", "middle", "last"],
)
async def test_a_rejection_skips_the_remaining_handlers(
    handlers: list[PipelineHandler], text: str
) -> None:
    result = await SafetyPipelineRunner(handlers).run(message())

    assert result.rejection == REJECTION
    assert result.text == text


async def test_an_error_in_a_handler_stops_the_pipeline() -> None:
    context = message()

    with pytest.raises(ConnectionError):
        await SafetyPipelineRunner([Append("a"), Fail(), Append("b")]).run(context)

    assert context.text == "a"


async def test_a_handler_works_without_a_runner() -> None:
    assert (await Append("a").handle(message("x"))).text == "xa"


async def test_one_runner_keeps_concurrent_messages_apart() -> None:
    runner = SafetyPipelineRunner([Append("a"), Append("b")])

    results = await asyncio.gather(*(runner.run(message(text)) for text in "123"))

    assert [result.text for result in results] == ["1ab", "2ab", "3ab"]


async def test_changing_the_list_later_does_not_change_the_pipeline() -> None:
    handlers: list[PipelineHandler] = [Append("a"), Reject()]
    runner = SafetyPipelineRunner(handlers)
    handlers.clear()

    assert (await runner.run(message())).rejection == REJECTION


def test_a_pipeline_without_handlers_is_refused() -> None:
    with pytest.raises(ValueError):
        SafetyPipelineRunner([])


async def test_a_rejection_is_logged_without_the_text(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.INFO):
        await SafetyPipelineRunner([Reject()]).run(message("my password is hunter2"))

    assert "Reject rejected a message of org org-1: fake_code" in caplog.text
    assert "hunter2" not in caplog.text


def test_the_repr_leaves_out_the_text() -> None:
    assert "hunter2" not in repr(message("my password is hunter2"))
