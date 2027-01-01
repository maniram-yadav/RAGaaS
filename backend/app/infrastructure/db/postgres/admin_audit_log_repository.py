"""`PostgresAdminAuditLogRepository` — `IAdminAuditLogRepository` on PostgreSQL.

Self-registers under `"postgres"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.repository_factory import register_admin_audit_log_repository
from app.domain.admin.entities import AdminAuditLog
from app.domain.admin.repository import IAdminAuditLogRepository
from app.infrastructure.db.postgres.models import AdminAuditLogModel
from app.infrastructure.db.postgres.session import get_postgres_sessionmaker


class PostgresAdminAuditLogRepository(IAdminAuditLogRepository):
    """SQLAlchemy 2.0 async implementation of `IAdminAuditLogRepository`."""

    def __init__(self, sessionmaker: async_sessionmaker[AsyncSession]) -> None:
        self._sessionmaker = sessionmaker

    async def add(self, entry: AdminAuditLog) -> AdminAuditLog:
        async with self._sessionmaker() as session:
            row = AdminAuditLogModel(
                id=entry.id,
                action=entry.action.value,
                target=entry.target,
                actor_id=entry.actor_id,
                actor_email=entry.actor_email,
                changes=entry.changes,
            )
            session.add(row)
            await session.commit()
            await session.refresh(row)
            return replace(entry, created_at=row.created_at)


@register_admin_audit_log_repository("postgres")
def _build_postgres_admin_audit_log_repository() -> IAdminAuditLogRepository:
    """Registry builder used by `RepositoryFactory.get_admin_audit_log_repository()`."""
    return PostgresAdminAuditLogRepository(get_postgres_sessionmaker())
