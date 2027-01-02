"""`PostgresConversationRepository` — the first `IConversationRepository`.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_conversation_repository
from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository
from app.infrastructure.db.postgres.models import ConversationModel, MessageModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


def _to_conversation(row: ConversationModel) -> Conversation:
    return Conversation(
        id=row.id,
        org_id=row.org_id,
        user_id=row.user_id,
        title=row.title,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _to_message(row: MessageModel) -> Message:
    return Message(
        id=row.id,
        conversation_id=row.conversation_id,
        role=MessageRole(row.role),
        content_markdown=row.content_markdown,
        intent=row.intent,
        sources_json=row.sources_json,
        masked_entities_json=row.masked_entities_json,
        tokens_used=row.tokens_used,
        latency_ms=row.latency_ms,
        created_at=row.created_at,
    )


class PostgresConversationRepository(IConversationRepository):
    """SQLAlchemy 2.0 async implementation of `IConversationRepository` (Postgres)."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        async with self._sessionmaker() as session:
            row = ConversationModel(
                id=conversation.id,
                org_id=conversation.org_id,
                user_id=conversation.user_id,
                title=conversation.title,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return _to_conversation(row)

    async def add_message(self, org_id: str, message: Message) -> Message:
        async with self._sessionmaker() as session:
            # One statement checks the tenant, bumps `updated_at` and locks the
            # conversation, so it can't be deleted before the message is in.
            found = await session.scalar(
                update(ConversationModel)
                .where(
                    ConversationModel.id == message.conversation_id,
                    ConversationModel.org_id == org_id,
                )
                .values(updated_at=func.now())
                .returning(ConversationModel.id)
            )
            if found is None:
                raise ConversationNotFoundError(message.conversation_id)
            row = MessageModel(
                id=message.id,
                conversation_id=message.conversation_id,
                role=MessageRole(message.role).value,
                content_markdown=message.content_markdown,
                intent=message.intent,
                sources_json=message.sources_json,
                masked_entities_json=message.masked_entities_json,
                tokens_used=message.tokens_used,
                latency_ms=message.latency_ms,
            )
            session.add(row)
            await session.flush()
            # Before the commit: after it, a delete that was waiting for the lock
            # may remove the message at once.
            await session.refresh(row)
            await session.commit()
            return _to_message(row)

    async def get_conversation(
        self, org_id: str, conversation_id: UUID
    ) -> ConversationHistory | None:
        async with self._sessionmaker() as session:
            conversation = await session.scalar(
                select(ConversationModel).where(
                    ConversationModel.id == conversation_id,
                    ConversationModel.org_id == org_id,
                )
            )
            if conversation is None:
                return None
            messages = await session.scalars(
                select(MessageModel)
                .where(MessageModel.conversation_id == conversation_id)
                # `id` only makes the order of equal timestamps stable.
                .order_by(MessageModel.created_at, MessageModel.id)
            )
            return ConversationHistory(
                conversation=_to_conversation(conversation),
                messages=[_to_message(row) for row in messages],
            )

    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(ConversationModel)
                .where(ConversationModel.org_id == org_id, ConversationModel.user_id == user_id)
                .order_by(ConversationModel.updated_at.desc(), ConversationModel.id)
            )
            return [_to_conversation(row) for row in rows]

    async def tokens_used_since(self, org_id: str, since: datetime) -> int:
        async with self._sessionmaker() as session:
            statement = (
                select(func.sum(MessageModel.tokens_used))
                .join(ConversationModel, ConversationModel.id == MessageModel.conversation_id)
                .where(
                    ConversationModel.org_id == org_id,
                    # Implied by the next one, but leaves out old conversations early.
                    ConversationModel.updated_at >= since,
                    MessageModel.created_at >= since,
                )
            )
            return int(await session.scalar(statement) or 0)

    async def delete_conversation(self, org_id: str, conversation_id: UUID) -> None:
        async with self._sessionmaker() as session:
            # The messages go with it: `messages.conversation_id` cascades.
            deleted = await session.scalar(
                delete(ConversationModel)
                .where(ConversationModel.id == conversation_id, ConversationModel.org_id == org_id)
                .returning(ConversationModel.id)
            )
            if deleted is None:
                raise ConversationNotFoundError(conversation_id)
            await session.commit()


@register_conversation_repository("postgres")
def _build_postgres_conversation_repository() -> IConversationRepository:
    """Registry builder used by `RepositoryFactory.get_conversation_repository()`."""
    return PostgresConversationRepository(get_postgres_sessionmaker())
