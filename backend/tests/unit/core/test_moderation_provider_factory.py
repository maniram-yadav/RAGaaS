"""`ModerationProviderFactory`: config-driven, registry-based resolution."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

# Self-register "openai" before the fixture below snapshots the registry.
import app.infrastructure.moderation.openai_provider  # noqa: F401
from app.core.config import ConfigService
from app.core.moderation_provider_factory import (
    MODERATION_PROVIDER_REGISTRY,
    ModerationProviderFactory,
    register_moderation_provider,
)
from app.core.settings import Settings
from app.domain.safety import IModerationProvider, ModerationProviderError, ModerationResult
from app.infrastructure.moderation.openai_provider import OpenAIModerationProvider


class _FakeProvider(IModerationProvider):
    async def check(self, text: str) -> ModerationResult:
        return ModerationResult()


class _FakeCollection:
    """A `system_config` collection holding one document with the given `safety` section."""

    def __init__(self, safety: dict[str, Any]) -> None:
        self._document = {"safety": safety}

    async def find_one(self, _filter: dict[str, Any], /) -> dict[str, Any]:
        return self._document

    async def update_one(
        self, _filter: dict[str, Any], update: dict[str, Any], /, upsert: bool = False
    ) -> None:
        self._document.update(update["$set"])


def _settings(**overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "openai_api_key": "",
        "openai_moderation_api_key": "sk-test",
        "safety_moderation_active": "openai",
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _config(safety: dict[str, Any] | None = None, **overrides: Any) -> ConfigService:
    collection = None if safety is None else _FakeCollection(safety)
    return ConfigService(collection=collection, settings=_settings(**overrides))


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    original = dict(MODERATION_PROVIDER_REGISTRY)
    yield
    MODERATION_PROVIDER_REGISTRY.clear()
    MODERATION_PROVIDER_REGISTRY.update(original)


def _use_settings(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> None:
    monkeypatch.setattr(
        "app.infrastructure.moderation.openai_provider.get_settings",
        lambda: _settings(**overrides),
    )


@pytest.fixture(autouse=True)
def _api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    _use_settings(monkeypatch)


async def test_get_returns_the_configured_provider() -> None:
    config = _config({"moderation": {"active": "openai"}}, safety_moderation_active="other")

    assert isinstance(await ModerationProviderFactory(config).get(), OpenAIModerationProvider)


@pytest.mark.parametrize("safety", [None, {"max_message_length": 100}, {"moderation": {}}])
async def test_env_default_fills_a_key_missing_from_mongo(safety: dict[str, Any] | None) -> None:
    register_moderation_provider("fake")(lambda _section: _FakeProvider())
    config = _config(safety, safety_moderation_active="fake")

    assert isinstance(await ModerationProviderFactory(config).get(), _FakeProvider)


async def test_new_provider_needs_only_a_registry_entry_and_follows_config_changes() -> None:
    sections: list[dict[str, Any]] = []

    @register_moderation_provider("fake")
    def _build(section: dict[str, Any]) -> IModerationProvider:
        sections.append(section)
        return _FakeProvider()

    config = _config({"moderation": {"active": "openai"}})
    factory = ModerationProviderFactory(config)
    assert isinstance(await factory.get(), OpenAIModerationProvider)

    await config.set("safety", {"moderation": {"active": "fake", "threshold": 0.5}})

    assert isinstance(await factory.get(), _FakeProvider)
    assert sections == [{"active": "fake", "threshold": 0.5}]


async def test_unregistered_provider_raises() -> None:
    factory = ModerationProviderFactory(_config({"moderation": {"active": "does-not-exist"}}))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get()


async def test_missing_api_key_raises_even_if_the_llm_key_is_set(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _use_settings(monkeypatch, openai_api_key="sk-llm", openai_moderation_api_key="")

    with pytest.raises(ModerationProviderError, match="OPENAI_MODERATION_API_KEY"):
        await ModerationProviderFactory(_config()).get()
