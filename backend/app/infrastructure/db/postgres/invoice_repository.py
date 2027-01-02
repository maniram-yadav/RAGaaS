"""`PostgresInvoiceRepository` — `IInvoiceRepository` on PostgreSQL.

Self-registers under `"postgres"` in `app.core.repository_factory`. An invoice
has no `org_id`, so every query goes through the subscription.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_invoice_repository
from app.domain.billing.errors import InvoiceNotFoundError, SubscriptionNotFoundError
from app.domain.billing.payments import InvoiceStatus
from app.domain.billing.repository import IInvoiceRepository
from app.domain.billing.subscriptions import Invoice, replaceable_statuses
from app.infrastructure.db.postgres.models import InvoiceModel, SubscriptionModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker

#: What a newer report replaces.
_STATE = ("amount", "currency", "status", "issued_at", "reported_at")


def _to_entity(row: InvoiceModel) -> Invoice:
    return Invoice(
        id=row.id,
        subscription_id=row.subscription_id,
        provider_invoice_id=row.provider_invoice_id,
        amount=row.amount,
        currency=row.currency,
        status=InvoiceStatus(row.status),
        issued_at=row.issued_at,
        reported_at=row.reported_at,
    )


class PostgresInvoiceRepository(IInvoiceRepository):
    """SQLAlchemy 2.0 async implementation of `IInvoiceRepository`."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def save(self, org_id: str, invoice: Invoice) -> Invoice:
        model = InvoiceModel
        statement = insert(model).values(
            id=invoice.id,
            subscription_id=invoice.subscription_id,
            provider_invoice_id=invoice.provider_invoice_id,
            amount=invoice.amount,
            currency=invoice.currency,
            status=invoice.status.value,
            issued_at=invoice.issued_at,
            reported_at=invoice.reported_at,
        )
        given = statement.excluded
        applies = or_(
            model.reported_at < given.reported_at,
            and_(
                model.reported_at == given.reported_at,
                model.status.in_(replaceable_statuses(invoice.status)),
            ),
        )
        # Conditions per column instead of a `WHERE`, which would return no row if
        # nothing is to be changed.
        upsert = statement.on_conflict_do_update(
            index_elements=[model.subscription_id, model.provider_invoice_id],
            set_={
                name: case((applies, given[name]), else_=getattr(model, name)) for name in _STATE
            },
        ).returning(model)
        async with self._sessionmaker() as session:
            # `FOR KEY SHARE`: the subscription can't be deleted before the commit,
            # but still be updated.
            owned = await session.scalar(
                select(SubscriptionModel.id)
                .where(
                    SubscriptionModel.id == invoice.subscription_id,
                    SubscriptionModel.org_id == org_id,
                )
                .with_for_update(read=True, key_share=True)
            )
            if owned is None:
                raise SubscriptionNotFoundError(invoice.subscription_id)
            stored = _to_entity((await session.scalars(upsert)).one())
            await session.commit()
            return stored

    async def get(self, org_id: str, invoice_id: UUID) -> Invoice | None:
        async with self._sessionmaker() as session:
            row = await session.scalar(
                select(InvoiceModel)
                .join(SubscriptionModel, SubscriptionModel.id == InvoiceModel.subscription_id)
                .where(InvoiceModel.id == invoice_id, SubscriptionModel.org_id == org_id)
            )
            return None if row is None else _to_entity(row)

    async def list_by_subscription(self, org_id: str, subscription_id: UUID) -> list[Invoice]:
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(InvoiceModel)
                .join(SubscriptionModel, SubscriptionModel.id == InvoiceModel.subscription_id)
                .where(
                    InvoiceModel.subscription_id == subscription_id,
                    SubscriptionModel.org_id == org_id,
                )
                .order_by(InvoiceModel.issued_at.desc(), InvoiceModel.id)
            )
            return [_to_entity(row) for row in rows]

    async def delete(self, org_id: str, invoice_id: UUID) -> None:
        async with self._sessionmaker() as session:
            deleted = await session.scalar(
                delete(InvoiceModel)
                .where(
                    InvoiceModel.id == invoice_id,
                    InvoiceModel.subscription_id == SubscriptionModel.id,
                    SubscriptionModel.org_id == org_id,
                )
                .returning(InvoiceModel.id)
                .execution_options(synchronize_session=False)
            )
            await session.commit()
        if deleted is None:
            raise InvoiceNotFoundError(invoice_id)


@register_invoice_repository("postgres")
def _build_postgres_invoice_repository() -> IInvoiceRepository:
    """Registry builder used by `RepositoryFactory.get_invoice_repository()`."""
    return PostgresInvoiceRepository(get_postgres_sessionmaker())
