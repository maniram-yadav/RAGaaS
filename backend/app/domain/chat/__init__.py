"""Chat domain: conversation/message services."""

from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import (
    AnswerGenerationError,
    ConversationNotFoundError,
    MessageRejectedError,
)
from app.domain.chat.repository import IConversationRepository
from app.domain.chat.service import AnswerStream, ChatService, ConversationService

__all__ = [
    "AnswerGenerationError",
    "AnswerStream",
    "ChatService",
    "Conversation",
    "ConversationHistory",
    "ConversationNotFoundError",
    "ConversationService",
    "IConversationRepository",
    "Message",
    "MessageRejectedError",
    "MessageRole",
]
