"""`LLMProviderFactory`: config-driven, registry-based resolution."""

from __future__ import annotations

import json
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

# Self-register "openai" before the fixture below snapshots the registry.
import app.infrastructure.llm.openai_provider  # noqa: F401
from app.core.config import ConfigService
from app.core.llm_provider_factory import (
    LLM_PROVIDER_REGISTRY,
    LLMProviderFactory,
    register_llm_provider,
)
from app.core.settings import Settings
from app.domain.generation.errors import LLMProviderError
from app.domain.generation.llm import ILLMProvider, LLMResponse
from app.infrastructure.llm.openai_provider import OpenAIProvider


class _FakeProvider(ILLMProvider):
    async def generate(
        self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
    ) -> LLMResponse:
        return LLMResponse(prompt)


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
        "llm_model": "model-from-env",
        "llm_temperature": 0.7,
        "llm_max_tokens": 111,
        "llm_embedding_active": "openai",
    }
    return Settings(_env_file=None, **{**values, **overrides})


def _config(llm: dict[str, Any] | None = None, **overrides: Any) -> ConfigService:
    collection = None if llm is None else _FakeCollection(llm)
    return ConfigService(collection=collection, settings=_settings(**overrides))


@pytest.fixture(autouse=True)
def _restore_registry() -> Iterator[None]:
    original = dict(LLM_PROVIDER_REGISTRY)
    yield
    LLM_PROVIDER_REGISTRY.clear()
    LLM_PROVIDER_REGISTRY.update(original)


@pytest.fixture(autouse=True)
def _api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.infrastructure.llm.openai_provider.get_settings", lambda: _settings())


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Mock the HTTP transport of factory-built providers; returns the request bodies."""
    bodies: list[dict[str, Any]] = []

    async def respond(_client: httpx.AsyncClient, request: httpx.Request, **_: Any) -> Any:
        bodies.append(json.loads(request.content))
        choice = {
            "index": 0,
            "message": {"role": "assistant", "content": "ok"},
            "finish_reason": "stop",
        }
        completion = {
            "id": "1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [choice],
        }
        return httpx.Response(200, json=completion, request=request)

    monkeypatch.setattr(httpx.AsyncClient, "send", respond)
    return bodies


@pytest.mark.asyncio
async def test_get_returns_openai_provider_using_the_configured_params(
    sent: list[dict[str, Any]],
) -> None:
    config = _config(
        {"active": "openai", "model": "model-from-mongo", "temperature": 0.9, "max_tokens": 222}
    )

    provider = await LLMProviderFactory(config).get()

    assert isinstance(provider, OpenAIProvider)
    assert provider.model == "model-from-mongo"
    assert (await provider.generate("hello")).text == "ok"
    [body] = sent
    assert (body["model"], body["temperature"], body["max_tokens"]) == (
        "model-from-mongo",
        0.9,
        222,
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("llm", [None, {"embedding_active": "openai"}])
async def test_env_defaults_fill_keys_missing_from_mongo(
    llm: dict[str, Any] | None, sent: list[dict[str, Any]]
) -> None:
    provider = await LLMProviderFactory(_config(llm)).get()

    assert isinstance(provider, OpenAIProvider)
    await provider.generate("hello")
    [body] = sent
    assert (body["model"], body["temperature"], body["max_tokens"]) == ("model-from-env", 0.7, 111)


@pytest.mark.asyncio
async def test_embedding_provider_does_not_affect_the_llm_provider() -> None:
    config = _config({"active": "openai", "embedding_active": "something-else"})

    assert isinstance(await LLMProviderFactory(config).get(), OpenAIProvider)


@pytest.mark.asyncio
async def test_new_provider_needs_only_a_registry_entry_and_follows_config_changes() -> None:
    openai_builder = LLM_PROVIDER_REGISTRY["openai"]
    register_llm_provider("fake")(lambda _section: _FakeProvider())
    config = _config({"active": "openai"})
    factory = LLMProviderFactory(config)
    assert isinstance(await factory.get(), OpenAIProvider)

    await config.set("llm", {"active": "fake"})

    assert isinstance(await factory.get(), _FakeProvider)
    assert LLM_PROVIDER_REGISTRY["openai"] is openai_builder


@pytest.mark.asyncio
async def test_unregistered_provider_raises() -> None:
    factory = LLMProviderFactory(_config({"active": "does-not-exist"}))

    with pytest.raises(ValueError, match="does-not-exist"):
        await factory.get()


@pytest.mark.asyncio
async def test_missing_api_key_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "app.infrastructure.llm.openai_provider.get_settings",
        lambda: _settings(openai_api_key=""),
    )

    with pytest.raises(LLMProviderError, match="OPENAI_API_KEY"):
        await LLMProviderFactory(_config()).get()
