"""`MongoInvoiceRepository` — `IInvoiceRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.

The invoices are in the record of their subscription (see
`app.infrastructure.db.mongo.subscription_repository`), so one update checks the
organization and writes. At some 250 bytes each, the 16 MB of a record are enough
for tens of thousands.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from pymongo import ReturnDocument

from app.core.repository_factory import register_invoice_repository
from app.domain.billing.errors import InvoiceNotFoundError, SubscriptionNotFoundError
from app.domain.billing.payments import InvoiceStatus
from app.domain.billing.repository import IInvoiceRepository
from app.domain.billing.subscriptions import Invoice, replaceable_statuses
from app.infrastructure.db.mongo.connection import (
    SUBSCRIPTIONS,
    MongoConnection,
    get_mongo_connection,
)


def _to_entity(subscription_id: UUID, record: Mapping[str, Any]) -> Invoice:
    return Invoice(
        id=record["id"],
        subscription_id=subscription_id,
        provider_invoice_id=record["provider_invoice_id"],
        amount=record["amount"],
        currency=record["currency"],
        status=InvoiceStatus(record["status"]),
        issued_at=record["issued_at"],
        reported_at=record["reported_at"],
    )


class MongoInvoiceRepository(IInvoiceRepository):
    """Motor implementation of `IInvoiceRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def save(self, org_id: str, invoice: Invoice) -> Invoice:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        # `$literal`, because a text like "$name" would otherwise be read as a field.
        provider_invoice_id = {"$literal": invoice.provider_invoice_id}
        state = {
            "$literal": {
                "amount": invoice.amount,
                "currency": invoice.currency,
                "status": invoice.status.value,
                "issued_at": invoice.issued_at,
                "reported_at": invoice.reported_at,
            }
        }
        ids = {"id": invoice.id, "provider_invoice_id": provider_invoice_id}
        added = {"$concatArrays": ["$invoices", [{"$mergeObjects": [ids, state]}]]}
        applies = {
            "$and": [
                {"$eq": ["$$this.provider_invoice_id", provider_invoice_id]},
                {
                    "$or": [
                        {"$lt": ["$$this.reported_at", invoice.reported_at]},
                        {
                            "$and": [
                                {"$eq": ["$$this.reported_at", invoice.reported_at]},
                                {"$in": ["$$this.status", replaceable_statuses(invoice.status)]},
                            ]
                        },
                    ]
                },
            ]
        }
        updated = {
            "$map": {
                "input": "$invoices",
                "in": {"$cond": [applies, {"$mergeObjects": ["$$this", state]}, "$$this"]},
            }
        }
        is_known = {"$in": [provider_invoice_id, "$invoices.provider_invoice_id"]}
        subscription = await collection.find_one_and_update(
            {"_id": invoice.subscription_id, "org_id": org_id},
            [{"$set": {"invoices": {"$cond": [is_known, updated, added]}}}],
            projection={
                "invoices": {"$elemMatch": {"provider_invoice_id": invoice.provider_invoice_id}}
            },
            return_document=ReturnDocument.AFTER,
        )
        if subscription is None:
            raise SubscriptionNotFoundError(invoice.subscription_id)
        return _to_entity(invoice.subscription_id, subscription["invoices"][0])

    async def get(self, org_id: str, invoice_id: UUID) -> Invoice | None:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        subscription = await collection.find_one(
            {"org_id": org_id, "invoices.id": invoice_id},
            {"invoices": {"$elemMatch": {"id": invoice_id}}},
        )
        if subscription is None:
            return None
        return _to_entity(subscription["_id"], subscription["invoices"][0])

    async def list_by_subscription(self, org_id: str, subscription_id: UUID) -> list[Invoice]:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        subscription = await collection.find_one(
            {"_id": subscription_id, "org_id": org_id}, {"invoices": True}
        )
        if subscription is None:
            return []
        invoices = [_to_entity(subscription_id, record) for record in subscription["invoices"]]
        invoices.sort(key=lambda invoice: invoice.id)
        invoices.sort(key=lambda invoice: invoice.issued_at, reverse=True)
        return invoices

    async def delete(self, org_id: str, invoice_id: UUID) -> None:
        collection = await self._connection.collection(SUBSCRIPTIONS)
        result = await collection.update_one(
            {"org_id": org_id, "invoices.id": invoice_id},
            {"$pull": {"invoices": {"id": invoice_id}}},
        )
        if not result.matched_count:
            raise InvoiceNotFoundError(invoice_id)


@register_invoice_repository("mongo")
def _build_mongo_invoice_repository() -> IInvoiceRepository:
    """Registry builder used by `RepositoryFactory.get_invoice_repository()`."""
    return MongoInvoiceRepository(get_mongo_connection())
