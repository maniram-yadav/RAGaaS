"""STORY-049: every factory follows `system_config` while the process runs.

Two `ConfigService` instances over one collection stand for two processes. Each
factory is created once, as its process-wide singleton is, and must still return
what is active now. The path of a real request is in `tests/integration/config`.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import pytest

from app.core import (
    embedding_provider_factory,
    llm_provider_factory,
    moderation_provider_factory,
    repository_factory,
    storage_factory,
    vector_store_factory,
)
from app.core.config import ConfigService
from app.core.settings import Settings
from tests.unit.core.test_config import FakeClock, FakeSystemConfigCollection

TTL = 30


@dataclass(frozen=True)
class Case:
    """One thing a factory resolves, and the setting that selects it."""

    registry: dict[str, Any]
    resolver: Callable[[ConfigService], Callable[[], Awaitable[Any]]]
    section: str
    values: Callable[[str], dict[str, Any]]


def _db(registry: dict[str, Any], method: str) -> Case:
    return Case(
        registry,
        lambda config: getattr(repository_factory.RepositoryFactory(config), method),
        "db",
        lambda name: {"active": name},
    )


CASES = {
    "users": _db(repository_factory.USER_REPOSITORY_REGISTRY, "get_user_repository"),
    "documents": _db(repository_factory.DOCUMENT_REPOSITORY_REGISTRY, "get_document_repository"),
    "conversations": _db(
        repository_factory.CONVERSATION_REPOSITORY_REGISTRY, "get_conversation_repository"
    ),
    "profiles": _db(
        repository_factory.TABULAR_PROFILE_REPOSITORY_REGISTRY, "get_tabular_profile_repository"
    ),
    "rows": _db(repository_factory.TABULAR_STORE_REGISTRY, "get_tabular_store"),
    "storage": Case(
        storage_factory.STORAGE_SERVICE_REGISTRY,
        lambda config: storage_factory.StorageFactory(config).get_storage_service,
        "storage",
        lambda name: {"active": name},
    ),
    "llm": Case(
        llm_provider_factory.LLM_PROVIDER_REGISTRY,
        lambda config: llm_provider_factory.LLMProviderFactory(config).get,
        "llm",
        lambda name: {"active": name},
    ),
    "embedding": Case(
        embedding_provider_factory.EMBEDDING_PROVIDER_REGISTRY,
        lambda config: embedding_provider_factory.EmbeddingProviderFactory(config).get,
        "llm",
        lambda name: {"embedding_active": name},
    ),
    "vector store": Case(
        vector_store_factory.VECTOR_STORE_REGISTRY,
        lambda config: vector_store_factory.VectorStoreFactory(config).get,
        "vectorstore",
        lambda name: {"active": name},
    ),
    "moderation": Case(
        moderation_provider_factory.MODERATION_PROVIDER_REGISTRY,
        lambda config: moderation_provider_factory.ModerationProviderFactory(config).get,
        "safety",
        lambda name: {"moderation": {"active": name}},
    ),
}


@pytest.fixture(params=CASES.values(), ids=CASES.keys())
def case(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> Case:
    """A case whose registry also has the backends `old` and `new`, built as their own name."""
    selected: Case = request.param
    for name in ("old", "new"):
        monkeypatch.setitem(selected.registry, name, lambda *_section, name=name: name)
    return selected


async def test_a_change_by_another_process_applies_once_the_ttl_has_expired(case: Case) -> None:
    collection, clock = FakeSystemConfigCollection(), FakeClock()
    settings = Settings(_env_file=None)
    other_process = ConfigService(collection, settings)
    resolve = case.resolver(ConfigService(collection, settings, TTL, clock))

    await other_process.set(case.section, case.values("old"))
    assert await resolve() == "old"

    await other_process.set(case.section, case.values("new"))
    clock.advance(TTL)
    assert await resolve() == "old"
    clock.advance(1)
    assert await resolve() == "new"


async def test_a_change_by_the_same_process_applies_at_once(case: Case) -> None:
    config = ConfigService(FakeSystemConfigCollection(), Settings(_env_file=None))
    resolve = case.resolver(config)

    for name in ("old", "new", "old"):
        await config.set(case.section, case.values(name))
        assert await resolve() == name


@pytest.mark.parametrize(
    ("name", "section", "key"),
    [
        ("storage", "storage", "local"),
        ("llm", "llm", "model"),
        ("embedding", "llm", "embedding_model"),
        ("vector store", "vectorstore", "url"),
    ],
)
async def test_a_changed_tunable_of_the_active_backend_applies_too(
    name: str, section: str, key: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = CASES[name]
    monkeypatch.setitem(case.registry, "same", lambda values: values[key])
    config = ConfigService(FakeSystemConfigCollection(), Settings(_env_file=None))
    resolve = case.resolver(config)

    for value in ("first", "second"):
        await config.set(section, {**case.values("same"), key: value})
        assert await resolve() == value


async def test_changing_a_storage_target_keeps_the_backend_named_by_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A stored section without `active` must not silently mean `local`."""
    registry = storage_factory.STORAGE_SERVICE_REGISTRY
    monkeypatch.setitem(registry, "cloud", lambda section: section["s3"]["bucket"])
    settings = Settings(_env_file=None, storage_active="cloud", aws_s3_bucket="first")
    config = ConfigService(FakeSystemConfigCollection(), settings)
    factory = storage_factory.StorageFactory(config)
    assert await factory.get_storage_service() == "first"

    await config.set("storage", {"s3": {"bucket": "second"}})

    assert await factory.get_storage_service() == "second"
