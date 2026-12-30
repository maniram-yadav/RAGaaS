"""Unit tests for `SanitizationHandler` (STORY-037)."""

from __future__ import annotations

import logging
import time
from uuid import uuid4

import pytest

from app.domain.safety import (
    MessageContext,
    PipelineHandler,
    SafetyPipelineRunner,
    SanitizationHandler,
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


def message(text: str) -> MessageContext:
    return MessageContext(org_id="org-1", user_id=uuid4(), text=text)


async def sanitize(text: str, *, escape_html: bool = False) -> str:
    result = await SanitizationHandler(escape_html=escape_html).handle(message(text))
    assert result.rejection is None
    return result.text


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("pass\x00word", "password"),
        ("\x1b[31mred\x07\x08\x7f", "[31mred"),
        ("a\x80\x9fb", "ab"),
        ("a\tb\nc", "a\tb\nc"),
        ("a\r\nb\rc\vd\fe\x85f\u2028g\u2029h", "a\nb\nc\nd\ne\nf\ng\nh"),
        ("\x00 Hi \x00", "Hi"),
    ],
    ids=["nul", "terminal", "c1", "tab-and-newline-kept", "line-breaks", "strips-again"],
)
async def test_control_characters_are_removed(text: str, clean: str) -> None:
    assert await sanitize(text) == clean


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("ig\u200bno\u2060re\ufeff", "ignore"),
        ("ig\u200cno\u200d\u200dre", "ignore"),
        ("pass\u00adword", "password"),
        ("abc\u202etxt.exe\u202c \u2066x\u2069", "abctxt.exe x"),
        ("Hi\U000e0049\U000e0067\U000e006e", "Hi"),
        ("می\u200cخواهم", "می\u200cخواهم"),
        ("क्\u200dष", "क्\u200dष"),
        ("👩\u200d💻 ❤\ufe0f\u200d🔥", "👩\u200d💻 ❤\ufe0f\u200d🔥"),
    ],
    ids=[
        "zero-width",
        "joiners-in-ascii",
        "soft-hyphen",
        "bidi",
        "tags",
        "persian-kept",
        "hindi-kept",
        "emoji-kept",
    ],
)
async def test_invisible_characters_are_removed_unless_they_have_a_use(
    text: str, clean: str
) -> None:
    assert await sanitize(text) == clean


@pytest.mark.parametrize(
    ("text", "clean"),
    [
        ("cafe\u0301", "caf\u00e9"),
        ("cafe\u200d\u0301", "caf\u00e9"),
        ("\u212b", "\u00c5"),
        ("ｉｇｎｏｒｅ　ａｌｌ", "ignore all"),
        ("𝐢𝐠𝐧𝐨𝐫𝐞 𝒶𝓁𝓁", "ignore all"),
        ("\uff76\uff9e", "\u30ac"),
        ("10² m, ½, ™, ①", "10² m, ½, ™, ①"),
        ("données 東京 Привет", "données 東京 Привет"),
    ],
    ids=[
        "composed",
        "composed-after-removal",
        "angstrom",
        "full-width",
        "mathematical",
        "half-width-katakana",
        "meaningful-forms-kept",
        "other-scripts-kept",
    ],
)
async def test_unicode_is_normalized(text: str, clean: str) -> None:
    assert await sanitize(text) == clean


@pytest.mark.parametrize(
    ("text", "escaped"),
    [
        (
            "<script>alert('x')</script>",
            "&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt;",
        ),
        ('<img src="x" onerror=y>', "&lt;img src=&quot;x&quot; onerror=y&gt;"),
        ("R&D", "R&amp;D"),
        ("&lt;b&gt;", "&amp;lt;b&amp;gt;"),
        ("＜script＞", "&lt;script&gt;"),
        ("<scr\x00ipt>", "&lt;script&gt;"),
    ],
    ids=["script", "attribute", "ampersand", "already-escaped", "full-width", "control-inside"],
)
async def test_html_is_escaped_when_asked(text: str, escaped: str) -> None:
    assert await sanitize(text, escape_html=True) == escaped


@pytest.mark.parametrize("text", ["<b>R&D</b>", "Is 'a' < \"b\"?", "&lt;"])
async def test_html_is_left_as_written_by_default(text: str) -> None:
    assert await sanitize(text) == text


@pytest.mark.parametrize("text", ["\x00", "\u200b \ufeff", "\u200d\u200c", "\u202e\n\x07"])
async def test_a_message_with_nothing_left_is_rejected(text: str) -> None:
    later = Record()
    runner = SafetyPipelineRunner([SchemaValidationHandler(), SanitizationHandler(), later])

    result = await runner.run(message(text))

    assert result.rejection is not None
    assert result.rejection.code == "message_empty"
    assert later.texts == []


async def test_a_message_that_grows_over_the_limit_is_rejected() -> None:
    later = Record()
    # U+0958 has no composed form in NFC, so it becomes two characters.
    runner = SafetyPipelineRunner([SchemaValidationHandler(3), SanitizationHandler(3), later])

    assert (await runner.run(message("\u0958a"))).rejection is None
    result = await runner.run(message("\u0958\u0958"))

    assert result.rejection is not None
    assert result.rejection.code == "message_too_long"
    assert later.texts == ["\u0915\u093ca"]


async def test_escaping_does_not_count_towards_the_limit() -> None:
    result = await SanitizationHandler(3, escape_html=True).handle(message("<&>"))

    assert result.rejection is None
    assert result.text == "&lt;&amp;&gt;"


async def test_a_rejected_text_is_not_quoted(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.DEBUG):
        result = await SafetyPipelineRunner([SanitizationHandler(3)]).run(message("hunter2\x00"))

    assert result.rejection is not None
    assert "hunter2" not in repr(result.rejection)
    assert "hunter2" not in caplog.text


@pytest.mark.parametrize(
    "text",
    [
        "e\u200d\x00\u0301",
        "\u0958\u200c\u200d ａ\r\r\n",
        "\u200b 👩\u200d💻\u200d \u202e",
        "ﾊﾟ\u200d",
    ],
)
async def test_sanitizing_twice_changes_nothing_more(text: str) -> None:
    once = await sanitize(text)

    assert await sanitize(once) == once


async def test_a_long_run_of_joiners_is_handled_quickly() -> None:
    text = "ی" + "\u200c" * 100_000 + "ی"

    started = time.perf_counter()
    result = await SanitizationHandler(len(text)).handle(message(text))

    assert result.text == text
    assert time.perf_counter() - started < 2


async def test_the_default_limit_is_that_of_schema_validation() -> None:
    limit = DEFAULT_MAX_MESSAGE_LENGTH
    handler = SanitizationHandler()

    assert (await handler.handle(message("x" * limit))).rejection is None
    assert (await handler.handle(message("x" * (limit + 1)))).rejection is not None
