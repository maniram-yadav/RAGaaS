"""`IConversationRepository` — the persistence abstraction for chat history.

Every method is scoped by `org_id`; another org's conversation behaves exactly
like one that doesn't exist. Within an org, only `list_conversations` is
limited to one user: callers of the other methods that must keep a
conversation private to its owner have to check `Conversation.user_id`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime
from uuid import UUID

from app.domain.chat.entities import Conversation, ConversationHistory, Message


class IConversationRepository(ABC):
    """Persistence contract for the `Conversation`/`Message` aggregate.

    The store assigns every timestamp, so that messages written by different
    servers are ordered by one clock. Timestamps set on an entity passed in are
    ignored; the returned entity carries the stored ones.
    """

    @abstractmethod
    async def create_conversation(self, conversation: Conversation) -> Conversation:
        """Persist a new, empty conversation and return the stored entity."""

    @abstractmethod
    async def add_message(self, org_id: str, message: Message) -> Message:
        """Append `message` to its conversation and return the stored entity.

        Also sets the conversation's `updated_at`.

        Raises:
            app.domain.chat.errors.ConversationNotFoundError: if `org_id` has
                no conversation `message.conversation_id`.
        """

    @abstractmethod
    async def get_conversation(
        self, org_id: str, conversation_id: UUID
    ) -> ConversationHistory | None:
        """Return the conversation with its messages in chronological order.

        Returns `None` if `org_id` has no such conversation.
        """

    @abstractmethod
    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        """Return the user's conversations in `org_id`, last active first."""

    @abstractmethod
    async def tokens_used_since(self, org_id: str, since: datetime) -> int:
        """Return the sum of `Message.tokens_used` of all users' messages from `since` on.

        Deleted conversations are missing from it.
        """

    @abstractmethod
    async def delete_conversation(self, org_id: str, conversation_id: UUID) -> None:
        """Delete the conversation and all of its messages.

        Raises:
            app.domain.chat.errors.ConversationNotFoundError: if `org_id` has
                no such conversation.
        """
