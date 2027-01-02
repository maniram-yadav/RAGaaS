"""`MongoConversationRepository` — `IConversationRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.

Messages have their own collection, because a MongoDB document is limited to
16 MB. A conversation being deleted has `deleting` set, and counts as gone.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from pymongo import ASCENDING, DESCENDING, ReturnDocument

from app.core.repository_factory import register_conversation_repository
from app.domain.chat.entities import Conversation, ConversationHistory, Message, MessageRole
from app.domain.chat.errors import ConversationNotFoundError
from app.domain.chat.repository import IConversationRepository
from app.infrastructure.db.mongo.connection import (
    CONVERSATIONS,
    MESSAGES,
    MongoConnection,
    get_mongo_connection,
    insert_with_server_time,
)
from app.infrastructure.db.mongo.json_text import from_json_text, to_json_text

_NOT_DELETING = {"deleting": {"$ne": True}}


def _to_conversation(record: Mapping[str, Any]) -> Conversation:
    return Conversation(
        id=record["_id"],
        org_id=record["org_id"],
        user_id=record["user_id"],
        title=record["title"],
        created_at=record["created_at"],
        updated_at=record["updated_at"],
    )


def _to_message(record: Mapping[str, Any]) -> Message:
    return Message(
        id=record["_id"],
        conversation_id=record["conversation_id"],
        role=MessageRole(record["role"]),
        content_markdown=record["content_markdown"],
        intent=record["intent"],
        sources_json=from_json_text(record["sources_json"]),
        masked_entities_json=from_json_text(record["masked_entities_json"]),
        tokens_used=record["tokens_used"],
        latency_ms=record["latency_ms"],
        created_at=record["created_at"],
    )


class MongoConversationRepository(IConversationRepository):
    """Motor implementation of `IConversationRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def create_conversation(self, conversation: Conversation) -> Conversation:
        conversations = await self._connection.collection(CONVERSATIONS)
        fields = {
            "org_id": conversation.org_id,
            "user_id": conversation.user_id,
            "title": conversation.title,
        }
        return _to_conversation(
            await insert_with_server_time(
                conversations, conversation.id, fields, ("created_at", "updated_at")
            )
        )

    async def add_message(self, org_id: str, message: Message) -> Message:
        conversations = await self._connection.collection(CONVERSATIONS)
        messages = await self._connection.collection(MESSAGES)
        found = {"_id": message.conversation_id, "org_id": org_id, **_NOT_DELETING}
        # Times have milliseconds only. Moving on by at least one keeps messages
        # added within the same millisecond in order.
        later = {"$max": ["$$NOW", {"$add": ["$updated_at", 1]}]}
        conversation = await conversations.find_one_and_update(
            found, [{"$set": {"updated_at": later}}], return_document=ReturnDocument.AFTER
        )
        if conversation is None:
            raise ConversationNotFoundError(message.conversation_id)
        record = {
            "_id": message.id,
            "conversation_id": message.conversation_id,
            "role": MessageRole(message.role).value,
            "content_markdown": message.content_markdown,
            "intent": message.intent,
            "sources_json": to_json_text(message.sources_json),
            "masked_entities_json": to_json_text(message.masked_entities_json),
            "tokens_used": message.tokens_used,
            "latency_ms": message.latency_ms,
            "created_at": conversation["updated_at"],
        }
        await messages.insert_one(record)
        # A delete that began meanwhile may have removed the messages before this
        # one was in. One that begins after this check removes it itself.
        if await conversations.find_one(found, {"_id": 1}) is None:
            await messages.delete_one({"_id": message.id})
            raise ConversationNotFoundError(message.conversation_id)
        return _to_message(record)

    async def get_conversation(
        self, org_id: str, conversation_id: UUID
    ) -> ConversationHistory | None:
        conversations = await self._connection.collection(CONVERSATIONS)
        messages = await self._connection.collection(MESSAGES)
        conversation = await conversations.find_one(
            {"_id": conversation_id, "org_id": org_id, **_NOT_DELETING}
        )
        if conversation is None:
            return None
        records = messages.find({"conversation_id": conversation_id}).sort(
            "created_at", ASCENDING
        )
        return ConversationHistory(
            conversation=_to_conversation(conversation),
            messages=[_to_message(record) async for record in records],
        )

    async def list_conversations(self, org_id: str, user_id: UUID) -> list[Conversation]:
        conversations = await self._connection.collection(CONVERSATIONS)
        records = conversations.find(
            {"org_id": org_id, "user_id": user_id, **_NOT_DELETING}
        ).sort([("updated_at", DESCENDING), ("_id", ASCENDING)])
        return [_to_conversation(record) async for record in records]

    async def tokens_used_since(self, org_id: str, since: datetime) -> int:
        conversations = await self._connection.collection(CONVERSATIONS)
        recent = {"$gte": since}
        totals = conversations.aggregate(
            [
                # A conversation's `updated_at` is never before its last message.
                {"$match": {"org_id": org_id, "updated_at": recent}},
                {
                    "$lookup": {
                        "from": MESSAGES,
                        "localField": "_id",
                        "foreignField": "conversation_id",
                        "pipeline": [
                            {"$match": {"created_at": recent}},
                            {"$project": {"tokens_used": 1}},
                        ],
                        "as": "message",
                    }
                },
                {"$unwind": "$message"},
                {"$group": {"_id": None, "tokens": {"$sum": "$message.tokens_used"}}},
            ]
        )
        return sum([int(total["tokens"]) async for total in totals])

    async def delete_conversation(self, org_id: str, conversation_id: UUID) -> None:
        """Delete the messages, then the conversation.

        If a step fails, the conversation is no longer shown to anyone, and the
        delete can be repeated.
        """
        conversations = await self._connection.collection(CONVERSATIONS)
        messages = await self._connection.collection(MESSAGES)
        owned = {"_id": conversation_id, "org_id": org_id}
        marked = await conversations.update_one(owned, {"$set": {"deleting": True}})
        if not marked.matched_count:
            raise ConversationNotFoundError(conversation_id)
        await messages.delete_many({"conversation_id": conversation_id})
        result = await conversations.delete_one(owned)
        if not result.deleted_count:  # A concurrent call was faster.
            raise ConversationNotFoundError(conversation_id)


@register_conversation_repository("mongo")
def _build_mongo_conversation_repository() -> IConversationRepository:
    """Registry builder used by `RepositoryFactory.get_conversation_repository()`."""
    return MongoConversationRepository(get_mongo_connection())
