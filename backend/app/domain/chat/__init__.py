"""Chat domain: conversation/message services."""

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository

__all__ = [
    "Conversation",
    "ConversationHistory",
    "ConversationNotFoundError",
    "IConversationRepository",
    "Message",
    "MessageRole",
]
