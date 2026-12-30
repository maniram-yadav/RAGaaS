"""Unit tests for `SchemaValidationHandler` (STORY-036)."""

from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

import pytest

from app.core.settings import Settings
from app.domain.safety import (
    MessageContext,
    PipelineHandler,
    SafetyPipelineRunner,
    SchemaValidationHandler,
)
from app.domain.safety.schema_validation import DEFAULT_MAX_MESSAGE_LENGTH


class Record(PipelineHandler):
    """A later handler that remembers the texts it was given."""

    def __init__(self) -> None:
        self.texts: list[str] = []

    async def handle(self, context: MessageContext) -> MessageContext:
        self.texts.append(context.text)
        return context


def message(text: Any) -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=text)


@pytest.mark.parametrize(
    ("text", "passed_on"),
    [
        ("Hi", "Hi"),
        ("0123456789", "0123456789"),
        ("  0123456789\n", "0123456789"),
        ("a\n\tb", "a\n\tb"),
        ("données", "données"),
        ("😀" * 10, "😀" * 10),
    ],
    ids=["short", "at-limit", "at-limit-when-stripped", "inner-whitespace", "accents", "emoji"],
)
async def test_a_valid_message_reaches_the_next_handler(text: str, passed_on: str) -> None:
    later = Record()

    result = await SafetyPipelineRunner([SchemaValidationHandler(10), later]).run(message(text))

    assert result.rejection is None
    assert later.texts == [passed_on]


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "message_empty"),
        (" \n\t\u00a0", "message_empty"),
        ("0123456789a", "message_too_long"),
        ("x" * 1_000_000, "message_too_long"),
        ("a\ud800", "message_malformed"),
        ("\udc00" * 11, "message_malformed"),
        (None, "message_malformed"),
        (b"bytes", "message_malformed"),
        (42, "message_malformed"),
    ],
    ids=[
        "empty",
        "blank",
        "one-over-limit",
        "huge",
        "lone-surrogate",
        "long-and-malformed",
        "missing",
        "bytes",
        "number",
    ],
)
async def test_an_invalid_message_is_rejected_before_later_handlers(text: Any, code: str) -> None:
    later = Record()

    result = await SafetyPipelineRunner([SchemaValidationHandler(10), later]).run(message(text))

    assert result.rejection is not None
    assert result.rejection.code == code
    assert later.texts == []


async def test_the_rejection_states_the_limit() -> None:
    result = await SchemaValidationHandler(10).handle(message("x" * 11))

    assert result.rejection is not None
    assert "10 characters" in result.rejection.message


@pytest.mark.parametrize("text", ["hunter2 hunter2", "hunter2\ud800"])
async def test_the_text_is_not_quoted(text: str, caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        result = await SafetyPipelineRunner([SchemaValidationHandler(10)]).run(message(text))

    assert result.rejection is not None
    assert "hunter2" not in repr(result.rejection)
    assert "hunter2" not in caplog.text


async def test_one_handler_can_check_many_messages() -> None:
    handler = SchemaValidationHandler(10)

    assert (await handler.handle(message(""))).rejection is not None
    assert (await handler.handle(message("Hi"))).rejection is None


@pytest.mark.parametrize("max_length", [0, -1])
def test_a_limit_that_allows_no_message_is_refused(max_length: int) -> None:
    with pytest.raises(ValueError):
        SchemaValidationHandler(max_length)


async def test_the_default_limit_is_the_configured_default() -> None:
    limit = Settings.model_fields["safety_max_message_length"].default

    assert limit == DEFAULT_MAX_MESSAGE_LENGTH
    handler = SchemaValidationHandler()
    assert (await handler.handle(message("x" * limit))).rejection is None
    assert (await handler.handle(message("x" * (limit + 1)))).rejection is not None
