"""The first check of the safety pipeline: is this a usable message at all (STORY-036)?"""

from __future__ import annotations

from typing import Annotated

from pydantic import StringConstraints, TypeAdapter, ValidationError

from app.domain.safety.pipeline import MessageContext, PipelineHandler, Rejection

DEFAULT_MAX_MESSAGE_LENGTH = 4000


class SchemaValidationHandler(PipelineHandler):
    """Rejects a message that is empty, too long or not valid Unicode text.

    Whitespace around the text is removed and doesn't count towards the length,
    as in `ChatMessageRequest`.
    """

    def __init__(self, max_length: int = DEFAULT_MAX_MESSAGE_LENGTH) -> None:
        """Set the limit, in characters (`safety.max_message_length`)."""
        if max_length < 1:
            raise ValueError("max_length must be at least 1")
        self._text: TypeAdapter[str] = TypeAdapter(
            Annotated[
                str,
                StringConstraints(
                    strict=True, strip_whitespace=True, min_length=1, max_length=max_length
                ),
            ]
        )
        # By Pydantic's error type. Any other error means the text is malformed.
        self._rejections = {
            "string_too_short": Rejection("message_empty", "Please enter a message."),
            "string_too_long": Rejection(
                "message_too_long",
                f"The message is too long. The limit is {max_length} characters.",
            ),
        }
        self._malformed = Rejection(
            "message_malformed", "The message contains text that can't be read."
        )

    async def handle(self, context: MessageContext) -> MessageContext:
        """Strip the text, or reject the message and leave its text as it was."""
        try:
            context.text = self._text.validate_python(context.text)
        except ValidationError as exc:
            # The error itself quotes the text, so only its type is used.
            context.rejection = self._rejections.get(exc.errors()[0]["type"], self._malformed)
        return context
