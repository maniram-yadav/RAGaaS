"""`EmbeddingProviderFactory`: config-driven, registry-based resolution."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

# Self-register "openai" before the fixture below snapshots the registry.
import app.infrastructure.embeddings.openai_provider  # noqa: F401
from app.core.config import ConfigService
from app.core.embedding_provider_factory import (
    EMBEDDING_PROVIDER_REGISTRY,
    EmbeddingProviderFactory,
    register_embedding_provider,
)
from app.core.settings import Settings
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.errors import EmbeddingProviderError
from app.infrastructure.embeddings.openai_provider import OpenAIEmbeddingProvider


class _FakeProvider(IEmbeddingProvider):
    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        return [[0.0] for _ in texts]

    async def embed_query(self, text: str) -> Vector:
        return [0.0]


class _FakeCollection:
    """A `system_config` collection holding one document with the given `llm` section."""

    def __init__(self, llm: dict[str, Any]) -> None:
        self._document = {"llm": llm}

    async def find_one(self, _filter: dict[str, Any], /) -> dict[str, Any]:
        return self._document

    async def update_one(
        self, _filter: dict[str, Any], update: dict[str, Any], /, upsert: bool = False
    ) -> None:
        self._document.update(update["$set"])


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "openai_api_key": "sk-test",
        "llm_active": "openai",
        "llm_embedding_active": "openai",
        "llm_embedding_model": "model-from-env",
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _config(llm: dict[str, Any] | None = None, **overrides: Any) -> ConfigService:
    collection = None if llm is None else _FakeCollection(llm)
    return ConfigService(collection=collection, settings=_settings(**overrides))


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    original = dict(EMBEDDING_PROVIDER_REGISTRY)
    yield
    EMBEDDING_PROVIDER_REGISTRY.clear()
    EMBEDDING_PROVIDER_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.infrastructure.embeddings.openai_provider.get_settings", lambda: _settings()
    )


@pytest.mark.asyncio
async def test_get_returns_openai_provider_with_the_configured_model() -> None:
    config = _config({"embedding_active": "openai", "embedding_model": "model-from-mongo"})

    provider = await EmbeddingProviderFactory(config).get()

    assert isinstance(provider, OpenAIEmbeddingProvider)
    assert provider.model == "model-from-mongo"


@pytest.mark.asyncio
async def test_get_uses_env_defaults_when_nothing_is_in_mongo() -> None:
    provider = await EmbeddingProviderFactory(_config()).get()

    assert isinstance(provider, OpenAIEmbeddingProvider)
    assert provider.model == "model-from-env"


@pytest.mark.asyncio
async def test_chat_provider_does_not_affect_the_embedding_provider() -> None:
    """Also covers an `llm` document that omits the embedding keys."""
    provider = await EmbeddingProviderFactory(_config({"active": "anthropic"})).get()

    assert isinstance(provider, OpenAIEmbeddingProvider)
    assert provider.model == "model-from-env"


@pytest.mark.asyncio
async def test_new_provider_needs_only_a_registry_entry_and_follows_config_changes() -> None:
    openai_builder = EMBEDDING_PROVIDER_REGISTRY["openai"]
    register_embedding_provider("fake")(lambda _section: _FakeProvider())
    config = _config({"embedding_active": "openai"})
    factory = EmbeddingProviderFactory(config)
    assert isinstance(await factory.get(), OpenAIEmbeddingProvider)

    await config.set("llm", {"embedding_active": "fake"})

    assert isinstance(await factory.get(), _FakeProvider)
    assert EMBEDDING_PROVIDER_REGISTRY["openai"] is openai_builder


@pytest.mark.asyncio
async def test_unregistered_provider_raises() -> None:
    factory = EmbeddingProviderFactory(_config({"embedding_active": "does-not-exist"}))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get()


@pytest.mark.asyncio
async def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.infrastructure.embeddings.openai_provider.get_settings",
        lambda: _settings(openai_api_key=""),
    )

    with pytest.raises(EmbeddingProviderError, match="OPENAI_API_KEY"):
        await EmbeddingProviderFactory(_config()).get()


def test_api_key_is_masked_in_settings_and_absent_from_the_llm_section(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-very-secret")
    settings = Settings(_env_file=None)

    assert settings.openai_api_key.get_secret_value() == "sk-very-secret"
    assert "sk-very-secret" not in repr(settings)
    llm_section = ConfigService(collection=None, settings=settings).default_section("llm")
    assert "sk-very-secret" not in repr(llm_section)
