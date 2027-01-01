"""`IAdminAuditLogRepository` — where the audit log of administrators' actions is kept."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.domain.admin.entities import AdminAuditLog


class IAdminAuditLogRepository(ABC):
    """Append-only persistence contract for `AdminAuditLog`."""

    @abstractmethod
    async def add(self, entry: AdminAuditLog) -> AdminAuditLog:
        """Store `entry` and return it with the time of the database server."""
