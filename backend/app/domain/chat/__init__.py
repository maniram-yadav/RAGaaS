"""Chat domain: conversation/message services."""

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import AnswerGenerationError, ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository
from app.domain.chat.service import ChatService, ConversationService

__all__ = [
    "AnswerGenerationError",
    "ChatService",
    "Conversation",
    "ConversationHistory",
    "ConversationNotFoundError",
    "ConversationService",
    "IConversationRepository",
    "Message",
    "MessageRole",
]
