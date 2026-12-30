"""Domain-level errors for the chat module, raised by every
`IConversationRepository` implementation instead of driver-specific ones.
"""

from __future__ import annotations

from uuid import UUID


class ConversationNotFoundError(Exception):
    """The conversation doesn't exist, or belongs to another org.

    The two cases are deliberately indistinguishable, so that a caller can't
    probe for other tenants' conversation ids.
    """

    def __init__(self, conversation_id: UUID) -> None:
        self.conversation_id = conversation_id
        super().__init__(f"No conversation found with id {conversation_id!s}")
