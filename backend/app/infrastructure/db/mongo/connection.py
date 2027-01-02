"""Motor client wiring for the MongoDB backend.

Connection details are bootstrap config, so they come from `Settings`, like
those of Postgres. `ConfigService` only says whether this backend is active.
"""

from __future__ import annotations

from collections.abc import Mapping
from functools import lru_cache
from typing import Any
from uuid import UUID

from bson.binary import UuidRepresentation
from bson.codec_options import CodecOptions
from motor.motor_asyncio import AsyncIOMotorClient, AsyncIOMotorCollection
from pymongo import ASCENDING, DESCENDING, IndexModel, ReadPreference, ReturnDocument

from app.core.settings import get_settings

USERS = "users"
DOCUMENTS = "documents"
CONVERSATIONS = "conversations"
MESSAGES = "messages"
COLUMN_PROFILES = "tabular_column_profiles"
TABULAR_ROWS = "tabular_rows"
ADMIN_AUDIT_LOGS = "admin_audit_logs"
PLANS = "plans"
SUBSCRIPTIONS = "subscriptions"
WEBHOOK_EVENTS = "webhook_events"

#: MongoDB has no migrations here: collections appear with the first write, and
#: creating an index that already exists does nothing.
_INDEXES: dict[str, list[IndexModel]] = {
    USERS: [IndexModel([("email", ASCENDING)], unique=True)],
    DOCUMENTS: [IndexModel([("org_id", ASCENDING), ("created_at", ASCENDING)])],
    CONVERSATIONS: [
        IndexModel([("org_id", ASCENDING), ("user_id", ASCENDING), ("updated_at", DESCENDING)])
    ],
    MESSAGES: [IndexModel([("conversation_id", ASCENDING), ("created_at", ASCENDING)])],
    COLUMN_PROFILES: [
        IndexModel([("document_id", ASCENDING), ("run", ASCENDING), ("position", ASCENDING)])
    ],
    TABULAR_ROWS: [
        IndexModel([("document_id", ASCENDING), ("run", ASCENDING), ("row_index", ASCENDING)])
    ],
    ADMIN_AUDIT_LOGS: [IndexModel([("created_at", ASCENDING)])],
    SUBSCRIPTIONS: [
        IndexModel([("provider", ASCENDING), ("provider_subscription_id", ASCENDING)], unique=True),
        IndexModel([("org_id", ASCENDING)]),
    ],
}


class MongoConnection:
    """Gives access to the collections, creating their indexes before the first use."""

    def __init__(self, client: AsyncIOMotorClient[dict[str, Any]], database: str) -> None:
        self._database = client.get_database(
            database,
            codec_options=CodecOptions(
                tz_aware=True, uuid_representation=UuidRepresentation.STANDARD
            ),
            # The repositories read what they just wrote; a secondary may lag behind.
            read_preference=ReadPreference.PRIMARY,
        )
        self._has_indexes = False

    async def collection(self, name: str) -> AsyncIOMotorCollection[dict[str, Any]]:
        """Return the collection `name`, one of the constants of this module."""
        if not self._has_indexes:
            for collection, indexes in _INDEXES.items():
                await self._database[collection].create_indexes(indexes)
            self._has_indexes = True
        return self._database[name]


@lru_cache
def get_mongo_connection() -> MongoConnection:
    """Return the process-wide connection (Singleton-via-DI).

    Its client stays bound to the event loop that first uses it, so tests must
    call `get_mongo_connection.cache_clear()` before using another loop.
    """
    settings = get_settings()
    client: AsyncIOMotorClient[dict[str, Any]] = AsyncIOMotorClient(settings.mongo_uri)
    return MongoConnection(client, settings.mongo_db)


async def insert_with_server_time(
    collection: AsyncIOMotorCollection[dict[str, Any]],
    record_id: UUID,
    values: Mapping[str, Any],
    time_fields: tuple[str, ...],
) -> dict[str, Any]:
    """Insert a record whose `time_fields` get the time of the database server.

    Only an update can use the server's clock. This one never changes an
    existing record: the filter doesn't match it, so the insert that follows
    fails. `time_fields` must include `created_at`.

    Raises:
        pymongo.errors.DuplicateKeyError: if the id or another unique value is taken.
    """
    # `$literal`, because a text like "$name" would otherwise be read as a field.
    fields: dict[str, Any] = {name: {"$literal": value} for name, value in values.items()}
    stored = await collection.find_one_and_update(
        {"_id": record_id, "created_at": {"$exists": False}},
        [{"$set": {**fields, **dict.fromkeys(time_fields, "$$NOW")}}],
        upsert=True,
        return_document=ReturnDocument.AFTER,
    )
    assert stored is not None  # An upsert always returns the new record.
    return stored
