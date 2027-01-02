"""The contract of `IConversationRepository`."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest

from app.domain.chat import Conversation, ConversationNotFoundError, Message, MessageRole
from app.domain.chat.repository import IConversationRepository
from app.infrastructure.db.mongo.conversation_repository import MongoConversationRepository
from app.infrastructure.db.postgres.conversation_repository import PostgresConversationRepository
from tests.contract.backends import ORG, OTHER_ORG, Backend, OnMongo, OnPostgres
from tests.contract.framework import Contract

LONG_AGO = datetime(2000, 1, 1, tzinfo=UTC)


def _message(conversation: Conversation, content: str = "Hi", **overrides: object) -> Message:
    values: dict[str, object] = {"role": MessageRole.USER, **overrides}
    return Message(
        conversation_id=conversation.id,
        content_markdown=content,
        **values,  # type: ignore[arg-type]
    )


async def _create(
    backend: Backend, user_id: UUID, org_id: str = ORG, title: str = "Leave"
) -> Conversation:
    created = await backend.conversations.create_conversation(
        Conversation(org_id=org_id, user_id=user_id, title=title)
    )
    await asyncio.sleep(0.005)  # Backends may store times in milliseconds.
    return created


class ConversationRepositoryContract(Contract):
    interface = IConversationRepository

    @pytest.fixture
    def subject(self, backend: Backend) -> IConversationRepository:
        return backend.conversations

    @pytest.fixture
    async def user_id(self, backend: Backend) -> UUID:
        return await backend.create_user()

    @pytest.fixture
    async def conversation(self, backend: Backend, user_id: UUID) -> Conversation:
        return await _create(backend, user_id)

    async def test_create_round_trip(self, backend: Backend, user_id: UUID) -> None:
        conversation = Conversation(
            org_id=ORG, user_id=user_id, title="$title", created_at=LONG_AGO, updated_at=LONG_AGO
        )

        created = await backend.conversations.create_conversation(conversation)

        assert (created.id, created.org_id, created.user_id, created.title) == (
            conversation.id,
            ORG,
            user_id,
            "$title",
        )
        # The store assigns the times.
        assert created.created_at == created.updated_at > LONG_AGO
        history = await backend.conversations.get_conversation(ORG, conversation.id)
        assert history is not None
        assert (history.conversation, history.messages) == (created, [])

    async def test_missing_conversation(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        missing = _message(conversation)
        missing.conversation_id = uuid4()

        assert await backend.conversations.get_conversation(ORG, uuid4()) is None
        with pytest.raises(ConversationNotFoundError):
            await backend.conversations.add_message(ORG, missing)
        with pytest.raises(ConversationNotFoundError):
            await backend.conversations.delete_conversation(ORG, uuid4())
        assert await backend.count_messages(missing.conversation_id) == 0

    async def test_messages_keep_the_order_they_were_added_in(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        added = [
            await backend.conversations.add_message(ORG, _message(conversation, f"turn {number}"))
            for number in range(50)
        ]

        history = await backend.conversations.get_conversation(ORG, conversation.id)

        assert history is not None
        assert history.messages == added

    async def test_message_round_trip_with_every_field(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        message = _message(
            conversation,
            "**$20** [1]",
            role=MessageRole.ASSISTANT,
            intent="qa_document",
            sources_json=[{"number": 1, "chunk_id": "c-1", "score": 1.0, "$ref": {"a.b": None}}],
            masked_entities_json=[{"category": "email", "count": 1}],
            tokens_used=321,
            latency_ms=1500,
            created_at=LONG_AGO,
        )

        stored = await backend.conversations.add_message(ORG, message)
        history = await backend.conversations.get_conversation(ORG, conversation.id)

        assert history is not None
        assert history.messages == [stored]
        assert stored.created_at > LONG_AGO
        message.created_at = stored.created_at
        assert stored == message

    async def test_unknown_fields_are_none_and_not_empty(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        await backend.conversations.add_message(ORG, _message(conversation))
        await backend.conversations.add_message(ORG, _message(conversation, sources_json=[]))

        history = await backend.conversations.get_conversation(ORG, conversation.id)

        assert history is not None
        unknown, empty = history.messages
        assert (unknown.intent, unknown.sources_json, unknown.masked_entities_json) == (None,) * 3
        assert (unknown.tokens_used, unknown.latency_ms) == (None, None)
        assert empty.sources_json == []

    async def test_a_message_updates_the_conversation(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        message = await backend.conversations.add_message(ORG, _message(conversation))

        history = await backend.conversations.get_conversation(ORG, conversation.id)

        assert history is not None
        assert history.conversation.created_at == conversation.created_at
        assert history.conversation.updated_at == message.created_at > conversation.updated_at

    async def test_list_puts_the_last_active_first(self, backend: Backend, user_id: UUID) -> None:
        older = await _create(backend, user_id, title="older")
        newer = await _create(backend, user_id, title="newer")
        before = await backend.conversations.list_conversations(ORG, user_id)

        await backend.conversations.add_message(ORG, _message(older))
        after = await backend.conversations.list_conversations(ORG, user_id)

        assert before == [newer, older]
        assert [conversation.id for conversation in after] == [older.id, newer.id]

    async def test_list_is_limited_to_the_org_and_user(
        self, backend: Backend, conversation: Conversation, user_id: UUID
    ) -> None:
        await _create(backend, await backend.create_user())
        await _create(backend, user_id, OTHER_ORG)

        assert await backend.conversations.list_conversations(ORG, user_id) == [conversation]

    async def test_tokens_used_since_sums_the_orgs_messages(self, backend: Backend) -> None:
        org_id, answer = f"org-{uuid4()}", {"role": MessageRole.ASSISTANT}
        users = [await backend.create_user(), await backend.create_user()]
        mine, colleagues = [await _create(backend, user, org_id) for user in users]
        others = await _create(backend, users[0], OTHER_ORG)
        add = backend.conversations.add_message
        early = await add(org_id, _message(mine, tokens_used=1_000, **answer))
        await asyncio.sleep(0.005)
        since = (await add(org_id, _message(mine))).created_at  # Has no tokens.
        await add(org_id, _message(mine, tokens_used=30, **answer))
        await add(org_id, _message(colleagues, tokens_used=4, **answer))
        await add(OTHER_ORG, _message(others, tokens_used=500, **answer))

        used = backend.conversations.tokens_used_since
        assert await used(org_id, since) == 34
        assert await used(org_id, early.created_at) == 1_034
        assert await used(org_id, datetime.now(UTC) + timedelta(days=1)) == 0
        assert await used("no-such-org", LONG_AGO) == 0

    async def test_delete_removes_the_conversation_and_only_its_messages(
        self, backend: Backend, conversation: Conversation, user_id: UUID
    ) -> None:
        kept = await _create(backend, user_id)
        for each in (conversation, conversation, kept):
            await backend.conversations.add_message(ORG, _message(each))

        await backend.conversations.delete_conversation(ORG, conversation.id)

        assert await backend.conversations.get_conversation(ORG, conversation.id) is None
        assert [
            listed.id for listed in await backend.conversations.list_conversations(ORG, user_id)
        ] == [kept.id]
        assert await backend.count_messages(conversation.id) == 0
        assert await backend.count_messages(kept.id) == 1

    async def test_messages_added_during_a_delete_leave_nothing_behind(
        self, backend: Backend, user_id: UUID
    ) -> None:
        for _ in range(10):
            conversation = await _create(backend, user_id)

            results = await asyncio.gather(
                *(
                    backend.conversations.add_message(ORG, _message(conversation))
                    for _ in range(4)
                ),
                backend.conversations.delete_conversation(ORG, conversation.id),
                *(
                    backend.conversations.add_message(ORG, _message(conversation))
                    for _ in range(4)
                ),
                return_exceptions=True,
            )

            errors = [result for result in results if isinstance(result, BaseException)]
            assert all(isinstance(error, ConversationNotFoundError) for error in errors), errors
            assert await backend.conversations.get_conversation(ORG, conversation.id) is None
            assert await backend.count_messages(conversation.id) == 0

    async def test_another_org_can_neither_read_extend_nor_delete(
        self, backend: Backend, conversation: Conversation
    ) -> None:
        await backend.conversations.add_message(ORG, _message(conversation, "private"))
        before = await backend.conversations.get_conversation(ORG, conversation.id)

        assert await backend.conversations.get_conversation(OTHER_ORG, conversation.id) is None
        with pytest.raises(ConversationNotFoundError):
            await backend.conversations.add_message(OTHER_ORG, _message(conversation, "intruder"))
        with pytest.raises(ConversationNotFoundError):
            await backend.conversations.delete_conversation(OTHER_ORG, conversation.id)

        assert before is not None
        assert await backend.conversations.get_conversation(ORG, conversation.id) == before


class TestPostgresConversationRepository(OnPostgres, ConversationRepositoryContract):
    implementation = PostgresConversationRepository


class TestMongoConversationRepository(OnMongo, ConversationRepositoryContract):
    implementation = MongoConversationRepository
