"""The `Conversation` and `Message` domain entities (plan §4.5/§6).

Plain dataclasses with no ORM dependency, like `app.domain.ingestion.entities`.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import Enum
from typing import Any
from uuid import UUID, uuid4


class MessageRole(str, Enum):
    """Who wrote a `Message`. Subclasses `str`, so it is stored as plain text."""

    USER = "user"
    ASSISTANT = "assistant"


def _utcnow() -> datetime:
    return datetime.now(UTC)


@dataclass(slots=True)
class Conversation:
    """A chat between one user and the assistant, without its messages.

    `updated_at` is the time of the last message, or of creation if there is
    none.
    """

    org_id: str
    user_id: UUID
    title: str
    id: UUID = field(default_factory=uuid4)
    created_at: datetime = field(default_factory=_utcnow)
    updated_at: datetime = field(default_factory=_utcnow)


@dataclass(slots=True)
class Message:
    """One turn of a conversation.

    The optional fields are `None` when not known, which differs from an empty
    list: `sources_json=[]` means "answered without sources".
    """

    conversation_id: UUID
    role: MessageRole
    content_markdown: str
    id: UUID = field(default_factory=uuid4)
    # Of a user message: what intent classification found.
    intent: str | None = None
    sources_json: list[dict[str, Any]] | None = None
    # Of a user message: what PII masking found, never the raw value.
    masked_entities_json: list[dict[str, Any]] | None = None
    tokens_used: int | None = None
    latency_ms: int | None = None
    created_at: datetime = field(default_factory=_utcnow)


@dataclass(frozen=True, slots=True)
class ConversationHistory:
    """A conversation together with its messages, oldest first."""

    conversation: Conversation
    messages: list[Message]
