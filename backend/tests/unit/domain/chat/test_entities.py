"""Unit tests for the `Conversation`/`Message` domain entities."""

from __future__ import annotations

from dataclasses import fields
from uuid import uuid4

from app.domain.chat import Conversation, Message, MessageRole


def test_conversation_has_exactly_the_planned_fields() -> None:
    assert {field.name for field in fields(Conversation)} == {
        "id", "org_id", "user_id", "title", "created_at", "updated_at",
    }  # fmt: skip


def test_message_has_exactly_the_planned_fields() -> None:
    assert {field.name for field in fields(Message)} == {
        "id", "conversation_id", "role", "content_markdown", "intent", "sources_json",
        "masked_entities_json", "tokens_used", "latency_ms", "created_at",
    }  # fmt: skip


def test_message_fields_filled_by_later_stories_default_to_none() -> None:
    message = Message(conversation_id=uuid4(), role=MessageRole.USER, content_markdown="Hi")

    assert message.intent is None
    assert message.sources_json is None
    assert message.masked_entities_json is None
    assert message.tokens_used is None
    assert message.latency_ms is None


def test_entities_generate_unique_ids_and_aware_timestamps() -> None:
    first, second = (Conversation(org_id="o", user_id=uuid4(), title="t") for _ in range(2))

    assert first.id != second.id
    assert first.created_at.tzinfo is not None
    assert first.updated_at.tzinfo is not None


def test_message_role_matches_plain_strings() -> None:
    assert {role.value for role in MessageRole} == {"user", "assistant"}
    assert MessageRole.USER == "user"
