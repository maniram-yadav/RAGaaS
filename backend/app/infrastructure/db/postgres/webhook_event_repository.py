"""`PostgresWebhookEventRepository` — `IWebhookEventRepository` on PostgreSQL.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_webhook_event_repository
from app.domain.billing.repository import IWebhookEventRepository
from app.infrastructure.db.postgres.models import WebhookEventModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


class PostgresWebhookEventRepository(IWebhookEventRepository):
    """SQLAlchemy 2.0 async implementation of `IWebhookEventRepository`."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def is_processed(self, provider: str, event_id: str) -> bool:
        async with self._sessionmaker() as session:
            return await session.get(WebhookEventModel, (provider, event_id)) is not None

    async def mark_processed(self, provider: str, event_id: str) -> None:
        statement = insert(WebhookEventModel).values(provider=provider, event_id=event_id)
        async with self._sessionmaker() as session:
            await session.execute(statement.on_conflict_do_nothing())
            await session.commit()


@register_webhook_event_repository("postgres")
def _build_postgres_webhook_event_repository() -> IWebhookEventRepository:
    """Registry builder used by `RepositoryFactory.get_webhook_event_repository()`."""
    return PostgresWebhookEventRepository(get_postgres_sessionmaker())
