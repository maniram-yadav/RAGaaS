"""The safety pipeline every inbound chat message passes through (plan §4.6).

`SafetyPipelineRunner` runs `PipelineHandler`s in order until one rejects the
message (Chain of Responsibility). It knows nothing about the checks: a new one
is a new handler in the list the runner is built with.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class Rejection:
    """Why a message was refused.

    `code` is a stable, machine-readable name chosen by the handler, such as
    `rate_limited`. `message` is shown to the user. Neither may quote the
    user's text, which can contain secrets; the code is also logged.
    """

    code: str
    message: str


@dataclass(slots=True)
class MessageContext:
    """An inbound message on its way through the pipeline, changed by the handlers.

    `text` is replaced when a handler cleans or masks it, so that the original
    isn't kept. It is left out of the `repr`, because it can contain secrets.
    """

    org_id: str
    user_id: UUID
    text: str = field(repr=False)
    # For `Message.intent`.
    intent: str | None = None
    # For `Message.masked_entities_json`: what was masked, never the raw value.
    masked_entities: list[dict[str, Any]] | None = None
    # Set by the handler that refuses the message.
    rejection: Rejection | None = None


class PipelineHandler(ABC):
    """One check or transformation of a message.

    One instance serves concurrent messages, so anything about a message
    belongs in its context, not in the handler.
    """

    @abstractmethod
    async def handle(self, context: MessageContext) -> MessageContext:
        """Return the context to pass on, or with `rejection` set to stop there.

        Raise only if the check itself fails. The message is then not
        processed any further.
        """


class SafetyPipelineRunner:
    """Runs the handlers in the given order and stops at the first rejection."""

    def __init__(self, handlers: Sequence[PipelineHandler]) -> None:
        if not handlers:
            raise ValueError("At least one handler is needed")
        self._handlers = tuple(handlers)

    async def run(self, context: MessageContext) -> MessageContext:
        """Return the final context. Check its `rejection` before using the message.

        An exception from a handler is not caught, so that a failed check can't
        let a message through.
        """
        for handler in self._handlers:
            context = await handler.handle(context)
            if context.rejection is not None:
                logger.info(
                    "%s rejected a message of org %s: %s",
                    type(handler).__name__,
                    context.org_id,
                    context.rejection.code,
                )
                break
        return context
