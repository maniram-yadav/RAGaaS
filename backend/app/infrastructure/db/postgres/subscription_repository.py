"""`PostgresSubscriptionRepository` — `ISubscriptionRepository` on PostgreSQL.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import and_, case, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_subscription_repository
from app.domain.billing.errors import SubscriptionNotFoundError, SubscriptionOwnerError
from app.domain.billing.payments import SubscriptionStatus
from app.domain.billing.repository import ISubscriptionRepository
from app.domain.billing.subscriptions import Subscription, replaceable_statuses
from app.infrastructure.db.postgres.models import SubscriptionModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker

#: What a newer report replaces.
_STATE = ("plan_id", "status", "current_period_end", "reported_at")


def _to_entity(row: SubscriptionModel) -> Subscription:
    return Subscription(
        id=row.id,
        org_id=row.org_id,
        plan_id=row.plan_id,
        provider=row.provider,
        provider_subscription_id=row.provider_subscription_id,
        status=SubscriptionStatus(row.status),
        current_period_end=row.current_period_end,
        reported_at=row.reported_at,
    )


class PostgresSubscriptionRepository(ISubscriptionRepository):
    """SQLAlchemy 2.0 async implementation of `ISubscriptionRepository`."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def save(self, subscription: Subscription) -> Subscription:
        model = SubscriptionModel
        statement = insert(model).values(
            id=subscription.id,
            org_id=subscription.org_id,
            plan_id=subscription.plan_id,
            provider=subscription.provider,
            provider_subscription_id=subscription.provider_subscription_id,
            status=subscription.status.value,
            current_period_end=subscription.current_period_end,
            reported_at=subscription.reported_at,
        )
        given = statement.excluded
        applies = and_(
            model.org_id == given.org_id,
            or_(
                model.reported_at < given.reported_at,
                and_(
                    model.reported_at == given.reported_at,
                    model.status.in_(replaceable_statuses(subscription.status)),
                ),
            ),
        )
        # Conditions per column instead of a `WHERE`, which would return no row if
        # nothing is to be changed.
        upsert = statement.on_conflict_do_update(
            index_elements=[model.provider, model.provider_subscription_id],
            set_={
                name: case((applies, given[name]), else_=getattr(model, name)) for name in _STATE
            },
        ).returning(model)
        async with self._sessionmaker() as session:
            stored = _to_entity((await session.scalars(upsert)).one())
            await session.commit()
        if stored.org_id != subscription.org_id:
            raise SubscriptionOwnerError(
                subscription.provider, subscription.provider_subscription_id
            )
        return stored

    async def get(self, org_id: str, subscription_id: UUID) -> Subscription | None:
        model = SubscriptionModel
        async with self._sessionmaker() as session:
            row = await session.scalar(
                select(model).where(model.id == subscription_id, model.org_id == org_id)
            )
            return None if row is None else _to_entity(row)

    async def get_by_provider_id(
        self, provider: str, provider_subscription_id: str
    ) -> Subscription | None:
        model = SubscriptionModel
        async with self._sessionmaker() as session:
            row = await session.scalar(
                select(model).where(
                    model.provider == provider,
                    model.provider_subscription_id == provider_subscription_id,
                )
            )
            return None if row is None else _to_entity(row)

    async def list_by_org(self, org_id: str) -> list[Subscription]:
        model = SubscriptionModel
        async with self._sessionmaker() as session:
            rows = await session.scalars(
                select(model)
                .where(model.org_id == org_id)
                .order_by(model.reported_at.desc(), model.id)
            )
            return [_to_entity(row) for row in rows]

    async def delete(self, org_id: str, subscription_id: UUID) -> None:
        model = SubscriptionModel
        async with self._sessionmaker() as session:
            # The foreign key of the invoices deletes them too.
            deleted = await session.scalar(
                delete(model)
                .where(model.id == subscription_id, model.org_id == org_id)
                .returning(model.id)
            )
            await session.commit()
        if deleted is None:
            raise SubscriptionNotFoundError(subscription_id)


@register_subscription_repository("postgres")
def _build_postgres_subscription_repository() -> ISubscriptionRepository:
    """Registry builder used by `RepositoryFactory.get_subscription_repository()`."""
    return PostgresSubscriptionRepository(get_postgres_sessionmaker())
