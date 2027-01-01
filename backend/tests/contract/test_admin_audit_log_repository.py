"""The contract of `IAdminAuditLogRepository`."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from uuid import uuid4

from app.domain.admin import AdminAction, AdminAuditLog
from tests.contract.backends import Backend, OnMongo, OnPostgres


def _entry(**overrides: object) -> AdminAuditLog:
    values: dict[str, object] = {
        "action": AdminAction.CONFIG_UPDATE,
        "target": "storage",
        "actor_id": uuid4(),
        "actor_email": "admin@example.com",
        "changes": {"s3.bucket": {"old": "", "new": "files"}},
        **overrides,
    }
    return AdminAuditLog(**values)  # type: ignore[arg-type]


class AdminAuditLogRepositoryContract:
    async def test_every_entry_is_kept_with_all_values(self, backend: Backend) -> None:
        # Nobody with this id exists: the account may be in another database.
        first = _entry(
            changes={
                "$ref": {"old": None, "new": 2**70},
                "a.b": {"old": 0.1, "new": ["$x", True, "é"]},
            }
        )
        second = _entry(action=AdminAction.CONFIG_UPDATE_FAILED, target="$llm")

        stored = [await backend.audit_log.add(first), await backend.audit_log.add(second)]

        entries = {entry.id: entry for entry in await backend.audit_entries()}
        assert [entries[first.id], entries[second.id]] == stored
        for given, kept in zip((first, second), stored, strict=True):
            assert (kept.id, kept.action, kept.target) == (given.id, given.action, given.target)
            assert (kept.actor_id, kept.actor_email) == (given.actor_id, given.actor_email)
            assert kept.changes == given.changes

    async def test_the_time_is_the_one_of_the_server(self, backend: Backend) -> None:
        stored = await backend.audit_log.add(_entry(created_at=datetime(2000, 1, 1, tzinfo=UTC)))

        assert abs(datetime.now(UTC) - stored.created_at) < timedelta(minutes=5)


class TestPostgresAdminAuditLogRepository(OnPostgres, AdminAuditLogRepositoryContract):
    pass


class TestMongoAdminAuditLogRepository(OnMongo, AdminAuditLogRepositoryContract):
    pass
