"""`MongoWebhookEventRepository` — `IWebhookEventRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from pymongo.errors import DuplicateKeyError

from app.core.repository_factory import register_webhook_event_repository
from app.domain.billing.repository import IWebhookEventRepository
from app.infrastructure.db.mongo.connection import (
    WEBHOOK_EVENTS,
    MongoConnection,
    get_mongo_connection,
)


def _id(provider: str, event_id: str) -> dict[str, str]:
    # Always in this order: MongoDB compares objects including the order of their fields.
    return {"provider": provider, "event_id": event_id}


class MongoWebhookEventRepository(IWebhookEventRepository):
    """Motor implementation of `IWebhookEventRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def is_processed(self, provider: str, event_id: str) -> bool:
        collection = await self._connection.collection(WEBHOOK_EVENTS)
        return await collection.find_one({"_id": _id(provider, event_id)}) is not None

    async def mark_processed(self, provider: str, event_id: str) -> None:
        collection = await self._connection.collection(WEBHOOK_EVENTS)
        try:
            await collection.insert_one(
                # The time isn't read by the application. It allows deleting old records.
                {"_id": _id(provider, event_id), "processed_at": datetime.now(UTC)}
            )
        except DuplicateKeyError:
            pass  # Already remembered.


@register_webhook_event_repository("mongo")
def _build_mongo_webhook_event_repository() -> IWebhookEventRepository:
    """Registry builder used by `RepositoryFactory.get_webhook_event_repository()`."""
    return MongoWebhookEventRepository(get_mongo_connection())
