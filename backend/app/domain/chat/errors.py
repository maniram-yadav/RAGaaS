"""Domain-level errors for the chat module."""

from __future__ import annotations

from uuid import UUID

from app.domain.safety import Rejection


class ConversationNotFoundError(Exception):
    """The conversation doesn't exist, or the caller may not access it.

    Raised by every `IConversationRepository` for another org's conversation,
    and by the chat services also for another user's. The cases are deliberately
    indistinguishable, so that a caller can't probe for conversation ids.
    """

    def __init__(self, conversation_id: UUID) -> None:
        self.conversation_id = conversation_id
        super().__init__(f"No conversation found with id {conversation_id!s}")


class MessageRejectedError(Exception):
    """The safety pipeline refused the message; nothing of it is stored."""

    def __init__(self, rejection: Rejection) -> None:
        self.rejection = rejection
        super().__init__(f"Message rejected: {rejection.code}")


class AnswerGenerationError(Exception):
    """No answer could be produced; the question is already in the conversation.

    `__cause__` is the retrieval or generation error.
    """

    def __init__(self, conversation_id: UUID) -> None:
        self.conversation_id = conversation_id
        super().__init__(f"Could not generate an answer in conversation {conversation_id!s}")
