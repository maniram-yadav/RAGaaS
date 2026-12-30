"""Integration tests for `PostgresConversationRepository` against a real
Postgres (testcontainers), migrated with Alembic.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.domain.chat import Conversation, ConversationNotFoundError, Message, MessageRole
from app.domain.users.entities import User
from app.infrastructure.db.postgres.conversation_repository import PostgresConversationRepository
from app.infrastructure.db.postgres.models import MessageModel
from app.infrastructure.db.postgres.user_repository import PostgresUserRepository

Sessionmaker = async_sessionmaker[AsyncSession]

ORG = "org-1"
OTHER_ORG = "org-2"


@pytest.fixture
def repo(postgres_sessionmaker: Sessionmaker) -> PostgresConversationRepository:
    return PostgresConversationRepository(postgres_sessionmaker)


async def _create_user(sessionmaker: Sessionmaker) -> UUID:
    user = await PostgresUserRepository(sessionmaker).create(
        User(email=f"chatter-{uuid4()}@example.com", hashed_password="hashed", name="Chatter")
    )
    return user.id


@pytest.fixture
async def user_id(postgres_sessionmaker: Sessionmaker) -> UUID:
    return await _create_user(postgres_sessionmaker)


@pytest.fixture
async def conversation(repo: PostgresConversationRepository, user_id: UUID) -> Conversation:
    return await repo.create_conversation(Conversation(org_id=ORG, user_id=user_id, title="Leave"))


def _message(conversation: Conversation, content: str = "Hi", **overrides: object) -> Message:
    values: dict[str, object] = {"role": MessageRole.USER, **overrides}
    return Message(
        conversation_id=conversation.id,
        content_markdown=content,
        **values,  # type: ignore[arg-type]
    )


async def _count_messages(sessionmaker: Sessionmaker, conversation_id: UUID) -> int:
    async with sessionmaker() as session:
        count = await session.scalar(
            select(func.count())
            .select_from(MessageModel)
            .where(MessageModel.conversation_id == conversation_id)
        )
    return count or 0


async def test_create_then_get_conversation(
    repo: PostgresConversationRepository, user_id: UUID
) -> None:
    conversation = Conversation(org_id=ORG, user_id=user_id, title="Leave policy")

    created = await repo.create_conversation(conversation)
    history = await repo.get_conversation(ORG, conversation.id)

    assert history is not None
    assert history.conversation == created
    assert history.messages == []
    assert (created.id, created.org_id, created.user_id, created.title) == (
        conversation.id,
        ORG,
        user_id,
        "Leave policy",
    )


async def test_get_missing_conversation_returns_none(
    repo: PostgresConversationRepository,
) -> None:
    assert await repo.get_conversation(ORG, uuid4()) is None


async def test_messages_are_returned_in_the_order_they_were_added(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    contents = [f"turn {number}" for number in range(10)]
    for content in contents:
        await repo.add_message(ORG, _message(conversation, content))

    history = await repo.get_conversation(ORG, conversation.id)

    assert history is not None
    assert [message.content_markdown for message in history.messages] == contents


async def test_messages_are_sorted_by_created_at_not_by_insertion(
    repo: PostgresConversationRepository,
    conversation: Conversation,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for content, minutes in [("third", 3), ("first", 1), ("second", 2)]:
        message = await repo.add_message(ORG, _message(conversation, content))
        async with postgres_sessionmaker() as session:
            await session.execute(
                update(MessageModel)
                .where(MessageModel.id == message.id)
                .values(created_at=start + timedelta(minutes=minutes))
            )
            await session.commit()

    history = await repo.get_conversation(ORG, conversation.id)

    assert history is not None
    assert [message.content_markdown for message in history.messages] == [
        "first",
        "second",
        "third",
    ]


async def test_store_assigns_message_timestamps(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    skewed = datetime(2000, 1, 1, tzinfo=UTC)

    stored = await repo.add_message(ORG, _message(conversation, created_at=skewed))

    assert stored.created_at >= conversation.created_at


async def test_message_round_trip_with_every_field(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    message = _message(
        conversation,
        "**20 days** [1]",
        role=MessageRole.ASSISTANT,
        intent="qa_document",
        sources_json=[{"number": 1, "chunk_id": "c-1", "page": 2}],
        masked_entities_json=[{"category": "email", "count": 1}],
        tokens_used=321,
        latency_ms=1500,
    )

    stored = await repo.add_message(ORG, message)
    history = await repo.get_conversation(ORG, conversation.id)

    assert history is not None
    assert history.messages == [stored]
    message.created_at = stored.created_at
    assert stored == message


async def test_unpopulated_fields_are_stored_as_sql_null(
    repo: PostgresConversationRepository,
    conversation: Conversation,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    stored = await repo.add_message(ORG, _message(conversation))

    async with postgres_sessionmaker() as session:
        matched = await session.scalar(
            select(MessageModel.id).where(
                MessageModel.id == stored.id,
                MessageModel.intent.is_(None),
                MessageModel.sources_json.is_(None),
                MessageModel.masked_entities_json.is_(None),
                MessageModel.tokens_used.is_(None),
                MessageModel.latency_ms.is_(None),
            )
        )
    assert matched == stored.id
    assert (stored.intent, stored.sources_json, stored.masked_entities_json) == (None, None, None)


async def test_empty_sources_stay_distinct_from_none(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    stored = await repo.add_message(ORG, _message(conversation, sources_json=[]))

    assert stored.sources_json == []


async def test_add_message_updates_the_conversation_timestamp(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    message = await repo.add_message(ORG, _message(conversation))

    history = await repo.get_conversation(ORG, conversation.id)

    assert history is not None
    assert history.conversation.created_at == conversation.created_at
    assert history.conversation.updated_at == message.created_at > conversation.updated_at


async def test_add_message_to_missing_conversation_raises(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    message = _message(conversation)
    message.conversation_id = uuid4()

    with pytest.raises(ConversationNotFoundError):
        await repo.add_message(ORG, message)


async def test_list_conversations_puts_the_last_active_first(
    repo: PostgresConversationRepository, user_id: UUID
) -> None:
    older, newer = [
        await repo.create_conversation(Conversation(org_id=ORG, user_id=user_id, title=title))
        for title in ("older", "newer")
    ]
    before = await repo.list_conversations(ORG, user_id)

    await repo.add_message(ORG, _message(older))
    after = await repo.list_conversations(ORG, user_id)

    assert [conversation.id for conversation in before] == [newer.id, older.id]
    assert [conversation.id for conversation in after] == [older.id, newer.id]


async def test_list_conversations_is_limited_to_the_org_and_user(
    repo: PostgresConversationRepository,
    conversation: Conversation,
    user_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    colleague_id = await _create_user(postgres_sessionmaker)
    await repo.create_conversation(Conversation(org_id=ORG, user_id=colleague_id, title="x"))
    await repo.create_conversation(Conversation(org_id=OTHER_ORG, user_id=user_id, title="y"))

    listed = await repo.list_conversations(ORG, user_id)

    assert [item.id for item in listed] == [conversation.id]


async def test_delete_removes_the_conversation_and_only_its_messages(
    repo: PostgresConversationRepository,
    conversation: Conversation,
    user_id: UUID,
    postgres_sessionmaker: Sessionmaker,
) -> None:
    kept = await repo.create_conversation(Conversation(org_id=ORG, user_id=user_id, title="kept"))
    await repo.add_message(ORG, _message(conversation))
    await repo.add_message(ORG, _message(kept))

    await repo.delete_conversation(ORG, conversation.id)

    assert await repo.get_conversation(ORG, conversation.id) is None
    assert await _count_messages(postgres_sessionmaker, conversation.id) == 0
    assert await _count_messages(postgres_sessionmaker, kept.id) == 1


async def test_delete_missing_conversation_raises(repo: PostgresConversationRepository) -> None:
    with pytest.raises(ConversationNotFoundError):
        await repo.delete_conversation(ORG, uuid4())


async def test_another_org_cannot_read_extend_or_delete_a_conversation(
    repo: PostgresConversationRepository, conversation: Conversation
) -> None:
    await repo.add_message(ORG, _message(conversation, "private"))
    before = await repo.get_conversation(ORG, conversation.id)

    assert await repo.get_conversation(OTHER_ORG, conversation.id) is None
    with pytest.raises(ConversationNotFoundError):
        await repo.add_message(OTHER_ORG, _message(conversation, "intruder"))
    with pytest.raises(ConversationNotFoundError):
        await repo.delete_conversation(OTHER_ORG, conversation.id)

    assert before is not None
    assert await repo.get_conversation(ORG, conversation.id) == before
