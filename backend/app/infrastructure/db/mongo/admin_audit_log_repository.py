"""`MongoAdminAuditLogRepository` — `IAdminAuditLogRepository` on MongoDB.

Self-registers under `"mongo"` in `app.core.repository_factory`.
"""

from __future__ import annotations

from dataclasses import replace

from app.core.repository_factory import register_admin_audit_log_repository
from app.domain.admin.entities import AdminAuditLog
from app.domain.admin.repository import IAdminAuditLogRepository
from app.infrastructure.db.mongo.connection import (
    ADMIN_AUDIT_LOGS,
    MongoConnection,
    get_mongo_connection,
    insert_with_server_time,
)
from app.infrastructure.db.mongo.json_text import to_json_text


class MongoAdminAuditLogRepository(IAdminAuditLogRepository):
    """Motor implementation of `IAdminAuditLogRepository`."""

    def __init__(self, connection: MongoConnection) -> None:
        self._connection = connection

    async def add(self, entry: AdminAuditLog) -> AdminAuditLog:
        stored = await insert_with_server_time(
            await self._connection.collection(ADMIN_AUDIT_LOGS),
            entry.id,
            {
                "action": entry.action.value,
                "target": entry.target,
                "actor_id": entry.actor_id,
                "actor_email": entry.actor_email,
                "changes": to_json_text(entry.changes),
            },
            ("created_at",),
        )
        return replace(entry, created_at=stored["created_at"])


@register_admin_audit_log_repository("mongo")
def _build_mongo_admin_audit_log_repository() -> IAdminAuditLogRepository:
    """Registry builder used by `RepositoryFactory.get_admin_audit_log_repository()`."""
    return MongoAdminAuditLogRepository(get_mongo_connection())
