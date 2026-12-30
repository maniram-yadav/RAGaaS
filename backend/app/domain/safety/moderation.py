"""The content-moderation check of the safety pipeline (STORY-040).

`ContentModerationHandler` asks an `IModerationProvider` whether a message has
disallowed content. Concrete providers live in `app.infrastructure.moderation`
and are resolved via `app.core.moderation_provider_factory.ModerationProviderFactory`.
"""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.domain.safety.pipeline import MessageContext, PipelineHandler, Rejection

logger = logging.getLogger(__name__)

_REJECTION = Rejection(
    "content_blocked",
    "This message can't be processed because it may contain content that isn't allowed.",
)


class ModerationProviderError(Exception):
    """Raised when an `IModerationProvider` is misconfigured or can't check a text.

    The message is safe to log or store: implementations must never include
    credentials, the checked text or raw vendor error text.
    """


@dataclass(frozen=True, slots=True)
class ModerationResult:
    """The disallowed categories found in a text; none if the text is allowed.

    The names are the provider's own, such as `hate/threatening`. They are logged.
    """

    blocked_categories: tuple[str, ...] = ()

    @property
    def blocked(self) -> bool:
        """Whether the text must not be processed."""
        return bool(self.blocked_categories)


class IModerationProvider(ABC):
    """Strategy interface for deciding whether a text has disallowed content."""

    @abstractmethod
    async def check(self, text: str) -> ModerationResult:
        """Return which disallowed categories `text` falls into.

        The caller waits for the answer, so implementations must limit the time
        they take.

        Raises:
            ModerationProviderError: if the text could not be checked, also
                because of a timeout. It must never be reported as allowed then.
        """


class ContentModerationHandler(PipelineHandler):
    """Rejects a message that the provider finds disallowed content in.

    The provider may be an external service, so this belongs after PII masking.
    """

    def __init__(self, provider: IModerationProvider) -> None:
        """Set the provider, normally the one of the `ModerationProviderFactory`."""
        self._provider = provider

    async def handle(self, context: MessageContext) -> MessageContext:
        """Reject the message if it is blocked. Never changes its text.

        An error of the provider is passed on. That stops the message, since an
        unchecked one must not get through.
        """
        result = await self._provider.check(context.text)
        if result.blocked:
            logger.info("Moderation blocked %s", ", ".join(result.blocked_categories))
            context.rejection = _REJECTION
        return context
