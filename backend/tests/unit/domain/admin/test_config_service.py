"""Unit tests for `AdminConfigService`: partial writes, auditing and its failures."""

from __future__ import annotations

from typing import Any

import pytest

from app.core.config import ConfigService
from app.core.settings import Settings
from app.domain.admin import (
    AdminAction,
    AdminAuditLog,
    ConfigNotSavedError,
    IAdminAuditLogRepository,
    InvalidConfigError,
)
from app.domain.admin.config_service import AdminConfigService
from app.domain.users.entities import Role, User
from tests.unit.core.test_config import FakeSystemConfigCollection

ADMIN = User(email="admin@example.com", hashed_password="x", name="Admin", role=Role.ADMIN)


class FakeAuditLog(IAdminAuditLogRepository):
    def __init__(self) -> None:
        self.entries: list[AdminAuditLog] = []
        self.broken = False

    async def add(self, entry: AdminAuditLog) -> AdminAuditLog:
        if self.broken:
            raise ConnectionError("The database is down")
        self.entries.append(entry)
        return entry


class FailingCollection(FakeSystemConfigCollection):
    """Refuses to store the given section."""

    def __init__(self, section: str) -> None:
        super().__init__()
        self._section = section

    async def update_one(
        self, filter_: dict[str, Any], update: dict[str, Any], upsert: bool = False
    ) -> None:
        if self._section in update["$set"]:
            raise ConnectionError("MongoDB is down")
        await super().update_one(filter_, update, upsert)


class Setup:
    def __init__(self, collection: FakeSystemConfigCollection) -> None:
        self.collection = collection
        self.logs = {"postgres": FakeAuditLog(), "mongo": FakeAuditLog()}
        self.config_service = ConfigService(collection, Settings(_env_file=None))
        self.service = AdminConfigService(self.config_service, self._audit_log_of)

    async def _audit_log_of(self, backend: str) -> IAdminAuditLogRepository:
        return self.logs[backend]

    @property
    def stored(self) -> dict[str, Any]:
        return self.collection.document or {}

    def audited(self, backend: str = "postgres") -> list[tuple[AdminAction, str, dict[str, Any]]]:
        return [(e.action, e.target, e.changes) for e in self.logs[backend].entries]


def _setup(stored: dict[str, Any] | None = None) -> Setup:
    return Setup(FakeSystemConfigCollection(stored))


async def test_a_partial_write_keeps_every_other_setting() -> None:
    setup = _setup({"llm": {"active": "ollama", "model": "llama3"}})

    update = await setup.service.update({"llm": {"max_tokens": 50}}, ADMIN)

    expected = {
        "active": "ollama",
        "model": "llama3",
        "temperature": 0.2,
        "max_tokens": 50,
        "embedding_active": "openai",
        "embedding_model": "text-embedding-3-small",
    }
    assert setup.stored == {"llm": expected}
    assert update.config["llm"] == expected
    assert await setup.service.read() == update.config
    assert setup.audited() == [
        (AdminAction.CONFIG_UPDATE, "llm", {"max_tokens": {"old": 1024, "new": 50}})
    ]
    (entry,) = setup.logs["postgres"].entries
    assert (entry.actor_id, entry.actor_email) == (ADMIN.id, ADMIN.email)


async def test_nested_settings_are_merged_and_null_removes_one() -> None:
    setup = _setup()
    override = {"ingestion": {"chunking": {"by_file_type": {"pdf": {"chunk_size": 500}}}}}

    await setup.service.update(override, ADMIN)
    chunking = setup.stored["ingestion"]["chunking"]
    assert chunking == {
        "chunk_size": 1000,
        "chunk_overlap": 200,
        "by_file_type": {"pdf": {"chunk_size": 500}},
    }

    remove = {"ingestion": {"chunking": {"by_file_type": {"pdf": None}}}}
    await setup.service.update(remove, ADMIN)
    assert setup.stored["ingestion"]["chunking"]["by_file_type"] == {}
    path = "chunking.by_file_type.pdf.chunk_size"
    assert [changes for _, _, changes in setup.audited()] == [
        {path: {"old": None, "new": 500}},
        {path: {"old": 500, "new": None}},
    ]


async def test_a_required_setting_cannot_be_removed() -> None:
    setup = _setup()
    with pytest.raises(InvalidConfigError, match="llm.model: Field required"):
        await setup.service.update({"llm": {"model": None}}, ADMIN)
    assert setup.stored == {}


async def test_sending_everything_back_changes_nothing() -> None:
    """Also with a section that could not be written, like `payment` has no provider yet."""
    setup = _setup()

    update = await setup.service.update(await setup.service.read(), ADMIN)

    assert update.warnings == []
    assert setup.collection.update_one_calls == 0
    assert setup.audited() == []


async def test_one_problem_refuses_the_whole_request() -> None:
    setup = _setup()
    patch = {
        "retrieval": {"top_k": 9},
        "db": {"active": "oracle"},
        "payment": {"active": "paypal"},
        "storage": None,
        "secrets": {},
    }

    with pytest.raises(InvalidConfigError) as error:
        await setup.service.update(patch, ADMIN)

    assert [problem.path for problem in error.value.problems] == [
        ("db", "active"),
        ("payment", "active"),
        ("storage",),
        ("secrets",),
    ]
    assert setup.stored == {}
    assert setup.audited() == []


async def test_what_another_process_changed_is_not_overwritten() -> None:
    setup = _setup()
    await setup.service.read()  # Fills the cache.
    setup.collection.document = {"safety": {"max_message_length": 7}}

    await setup.service.update({"safety": {"rate_limit": {"requests_per_minute": 3}}}, ADMIN)

    assert setup.stored["safety"]["max_message_length"] == 7


async def test_settings_put_into_mongo_by_hand_are_not_shown_or_audited() -> None:
    setup = _setup({"llm": {"active": "ollama", "api_key": "hunter2", "_comment": "x"}})

    assert "hunter2" not in str(await setup.service.read())
    await setup.service.update({"llm": {"model": "llama3"}}, ADMIN)

    assert "hunter2" not in str(setup.stored)
    assert setup.audited()[0][2].keys() == {"model"}


async def test_switching_the_database_is_recorded_in_both() -> None:
    setup = _setup()

    update = await setup.service.update(
        {"db": {"active": "mongo"}, "retrieval": {"top_k": 9}}, ADMIN
    )

    switch = (AdminAction.CONFIG_UPDATE, "db", {"active": {"old": "postgres", "new": "mongo"}})
    top_k = (AdminAction.CONFIG_UPDATE, "retrieval", {"top_k": {"old": 5, "new": 9}})
    # The database comes last, so the other change is audited where the actor is from.
    assert setup.audited("postgres") == [top_k, switch]
    assert setup.audited("mongo") == [switch]
    (warning,) = update.warnings
    assert "needs an account there" in warning

    await setup.service.update({"retrieval": {"top_k": 5}}, ADMIN)
    assert len(setup.audited("mongo")) == 2


async def test_a_new_database_that_does_not_work_is_refused() -> None:
    setup = _setup()
    setup.logs["mongo"].broken = True

    with pytest.raises(ConfigNotSavedError):
        await setup.service.update({"db": {"active": "mongo"}}, ADMIN)

    assert setup.stored == {}
    assert [action for action, _, _ in setup.audited()] == [
        AdminAction.CONFIG_UPDATE,
        AdminAction.CONFIG_UPDATE_FAILED,
    ]


async def test_nothing_is_changed_without_an_audit_entry() -> None:
    setup = _setup()
    setup.logs["postgres"].broken = True

    with pytest.raises(ConfigNotSavedError):
        await setup.service.update({"retrieval": {"top_k": 9}}, ADMIN)

    assert setup.stored == {}


async def test_a_failed_write_is_recorded_and_says_what_was_saved() -> None:
    setup = Setup(FailingCollection("safety"))
    patch = {
        "retrieval": {"top_k": 9},
        "safety": {"max_message_length": 7},
        "db": {"active": "mongo"},
    }

    with pytest.raises(ConfigNotSavedError) as error:
        await setup.service.update(patch, ADMIN)

    assert (error.value.section, error.value.saved) == ("safety", ["retrieval"])
    assert setup.stored.keys() == {"retrieval"}
    assert [(action.value, target) for action, target, _ in setup.audited()] == [
        ("config.update", "retrieval"),
        ("config.update", "safety"),
        ("config.update_failed", "safety"),
    ]
    first, failure = setup.logs["postgres"].entries[1:]
    assert first.id != failure.id


async def test_warnings_name_the_consequences_of_a_switch() -> None:
    setup = _setup()
    patch = {
        "storage": {"active": "s3", "s3": {"bucket": "b", "region": "eu-west-1"}},
        "llm": {"active": "ollama", "model": "llama3", "embedding_model": "other"},
    }

    update = await setup.service.update(patch, ADMIN)

    assert len(update.warnings) == 3
    assert any("No files were moved" in warning for warning in update.warnings)
    assert any("embedded again" in warning for warning in update.warnings)
