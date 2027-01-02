"""`MongoSubscriptionRepository` — `ISubscriptionRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.

A record also holds the invoices of the subscription, in the array `invoices`
that `MongoInvoiceRepository` maintains. So they are always deleted together, and
no invoice can be added to a subscription that is gone.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pymongo import ASCENDING, DESCENDING, ReturnDocument
from pymongo.errors import DuplicateKeyError

from app.core.repository_factory import register_subscription_repository
from app.domain.billing.errors import SubscriptionNotFoundError, SubscriptionOwnerError
from app.domain.billing.payments import SubscriptionStatus
from app.domain.billing.repository import ISubscriptionRepository
from app.domain.billing.subscriptions import Subscription, replaceable_statuses
from app.infrastructure.db.mongo.connection import (
    SUBSCRIPTIONS,
    MongoConnection,
    get_mongo_connection,
)

_WITHOUT_INVOICES = {"invoices": False}


def _to_entity(record: Mapping[str, Any]) -> Subscription:
    return Subscription(
        id=record["_id"],
        org_id=record["org_id"],
        plan_id=record["plan_id"],
        provider=record["provider"],
        provider_subscription_id=record["provider_subscription_id"],
        status=SubscriptionStatus(record["status"]),
        current_period_end=record["current_period_end"],
        reported_at=record["reported_at"],
    )


class MongoSubscriptionRepository(ISubscriptionRepository):
    """Motor implementation of `ISubscriptionRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def save(self, subscription: Subscription) -> Subscription:
        try:
            stored = await self._upsert(subscription)
        except DuplicateKeyError:
            # Another call created the record at the same moment, so now it exists.
            stored = await self._upsert(subscription)
        if stored.org_id != subscription.org_id:
            raise SubscriptionOwnerError(
                subscription.provider, subscription.provider_subscription_id
            )
        return stored

    async def _upsert(self, subscription: Subscription) -> Subscription:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        # `$literal`, because a text like "$name" would otherwise be read as a field.
        org_id = {"$literal": subscription.org_id}
        state = {
            "plan_id": subscription.plan_id,
            "status": subscription.status.value,
            "current_period_end": subscription.current_period_end,
            "reported_at": subscription.reported_at,
        }
        # In a new record the fields are missing, which counts as less than any time.
        applies = {
            "$and": [
                {"$eq": [{"$ifNull": ["$org_id", org_id]}, org_id]},
                {
                    "$or": [
                        {"$lt": ["$reported_at", subscription.reported_at]},
                        {
                            "$and": [
                                {"$eq": ["$reported_at", subscription.reported_at]},
                                {"$in": ["$status", replaceable_statuses(subscription.status)]},
                            ]
                        },
                    ]
                },
            ]
        }
        record = await collection.find_one_and_update(
            {
                "provider": subscription.provider,
                "provider_subscription_id": subscription.provider_subscription_id,
            },
            [
                {
                    "$set": {
                        "_id": {"$ifNull": ["$_id", subscription.id]},
                        "org_id": {"$ifNull": ["$org_id", org_id]},
                        "invoices": {"$ifNull": ["$invoices", []]},
                        **{
                            name: {"$cond": [applies, {"$literal": value}, f"${name}"]}
                            for name, value in state.items()
                        },
                    }
                }
            ],
            upsert=True,
            projection=_WITHOUT_INVOICES,
            return_document=ReturnDocument.AFTER,
        )
        assert record is not None  # An upsert always returns the record.
        return _to_entity(record)

    async def get(self, org_id: str, subscription_id: UUID) -> Subscription | None:
        return await self._find_one({"_id": subscription_id, "org_id": org_id})

    async def get_by_provider_id(
        self, provider: str, provider_subscription_id: str
    ) -> Subscription | None:
        return await self._find_one(
            {"provider": provider, "provider_subscription_id": provider_subscription_id}
        )

    async def _find_one(self, query: dict[str, Any]) -> Subscription | None:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        record = await collection.find_one(query, _WITHOUT_INVOICES)
        return None if record is None else _to_entity(record)

    async def list_by_org(self, org_id: str) -> list[Subscription]:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        records = collection.find({"org_id": org_id}, _WITHOUT_INVOICES).sort(
            [("reported_at", DESCENDING), ("_id", ASCENDING)]
        )
        return [_to_entity(record) async for record in records]

    async def delete(self, org_id: str, subscription_id: UUID) -> None:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        result = await collection.delete_one({"_id": subscription_id, "org_id": org_id})
        if not result.deleted_count:
            raise SubscriptionNotFoundError(subscription_id)


@register_subscription_repository("mongo")
def _build_mongo_subscription_repository() -> ISubscriptionRepository:
    """Registry builder used by `RepositoryFactory.get_subscription_repository()`."""
    return MongoSubscriptionRepository(get_mongo_connection())
