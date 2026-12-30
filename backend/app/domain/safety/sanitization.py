"""The second check of the safety pipeline: clean the text up (STORY-037)."""

from __future__ import annotations

import html
import re
import unicodedata

from app.domain.safety.pipeline import MessageContext, PipelineHandler
from app.domain.safety.schema_validation import (
    DEFAULT_MAX_MESSAGE_LENGTH,
    SchemaValidationHandler,
)

_LINE_BREAK = re.compile("\r\n|[\r\v\f\x85\u2028\u2029]")

# Control characters except tab and newline, and invisible characters that can hide text or
# change the order it is displayed in: soft hyphen, zero-width space, byte order mark,
# bidirectional controls, interlinear annotations and tags.
_UNWANTED = re.compile(
    "[\x00-\x08\x0e-\x1f\x7f-\x9f\u00ad\u061c\u180e\u200b\u200e\u200f\u202a-\u202e"
    "\u2060-\u206f\ufeff\ufff9-\ufffb\U000e0000-\U000e007f]"
)

# Zero-width (non-)joiners are part of emoji and of Persian and Indic words, so they are only
# unwanted at the start or end of the text or next to an ASCII character.
# The possessive `++` keeps the time linear for a long run of them.
_STRAY_JOINERS = re.compile(
    "(?<![^\x00-\x7f])[\u200c\u200d]++" "|(?<![\u200c\u200d])[\u200c\u200d]++(?![^\x00-\x7f])"
)

# Full-width, half-width and styled (such as mathematical bold) forms of ordinary characters.
_LOOKALIKE_FORMS = ("<wide>", "<narrow>", "<font>")


class SanitizationHandler(PipelineHandler):
    """Removes control and invisible characters and normalizes the Unicode text.

    Cleaning can empty or lengthen a text, so the result is validated again, with
    the rejections of `SchemaValidationHandler`.
    """

    def __init__(
        self, max_length: int = DEFAULT_MAX_MESSAGE_LENGTH, *, escape_html: bool = False
    ) -> None:
        """Set the limit, in characters (`safety.max_message_length`).

        `escape_html` is only for text that is inserted into HTML as it is. The
        frontend escapes when it renders, and the LLM, retrieval and storage need
        what the user wrote. The limit applies to the text before escaping.
        """
        self._validation = SchemaValidationHandler(max_length)
        self._escape_html = escape_html

    async def handle(self, context: MessageContext) -> MessageContext:
        """Replace the text with the clean one, or reject the message."""
        context.text = _clean(context.text)
        context = await self._validation.handle(context)
        if self._escape_html and context.rejection is None:
            context.text = html.escape(context.text)
        return context


def _clean(text: str) -> str:
    text = _LINE_BREAK.sub("\n", text)
    text = _UNWANTED.sub("", text)
    text = "".join(map(_fold_lookalike, text))
    text = _STRAY_JOINERS.sub("", text)
    # Last, because the steps before can bring a letter and its accent together.
    return unicodedata.normalize("NFC", text)


def _fold_lookalike(char: str) -> str:
    """Fold only some compatibility forms: NFKC for all would turn 10² into 102."""
    if unicodedata.decomposition(char).startswith(_LOOKALIKE_FORMS):
        return unicodedata.normalize("NFKC", char)
    return char
