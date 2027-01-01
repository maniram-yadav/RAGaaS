"""Switching `system_config.llm.active` changes the provider, with no change to the
generation module (the story's second acceptance criterion).

Everything but the vendors' APIs and the config collection is real: the generation
chain is built the same way each time, from whatever `LLMProviderFactory` returns.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest

from app.core.config import ConfigService
from app.core.llm_provider_factory import LLMProviderFactory
from app.core.settings import Settings
from app.domain.generation import GenerationChainBuilder, GenerationRequest
from app.domain.processing import ChunkFilter
from app.domain.retrieval import IRetriever, RetrievedChunk
from tests.contract.llm_backends import (
    FakeAnthropic,
    FakeAzureOpenAI,
    FakeLLMApi,
    FakeOllama,
    FakeOpenAI,
)

#: `llm.active` -> the host its requests must go to, and that host's fake API.
VENDORS: dict[str, tuple[str, type[FakeLLMApi]]] = {
    "openai": ("api.openai.com", FakeOpenAI),
    "anthropic": ("api.anthropic.com", FakeAnthropic),
    "azure_openai": ("my-resource.openai.azure.com", FakeAzureOpenAI),
    "ollama": ("ollama.internal", FakeOllama),
}
SETTINGS: dict[str, Any] = {
    "openai_api_key": "key-openai",
    "anthropic_api_key": "key-anthropic",
    "azure_openai_api_key": "key-azure",
    "azure_openai_endpoint": "https://my-resource.openai.azure.com/",
    "ollama_base_url": "http://ollama.internal:11434",
}


class InMemoryConfig:
    """An empty `system_config` collection."""

    def __init__(self) -> None:
        self._document: dict[str, Any] = {}

    async def find_one(self, _filter: dict[str, Any], /) -> dict[str, Any]:
        return self._document

    async def update_one(
        self, _filter: dict[str, Any], update: dict[str, Any], /, upsert: bool = False
    ) -> None:
        self._document.update(update["$set"])


@pytest.fixture
def apis(monkeypatch: pytest.MonkeyPatch) -> dict[str, FakeLLMApi]:
    """One fake API per vendor, reached by the host name of the request."""
    by_host = {host: api_class() for host, api_class in VENDORS.values()}

    async def route(_transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        return by_host[request.url.host](request)

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", route)
    for name in ("ANTHROPIC_BASE_URL", "ANTHROPIC_API_URL", "OPENAI_API_BASE", "OPENAI_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    settings = Settings(_env_file=None, **SETTINGS)
    for name in VENDORS:
        monkeypatch.setattr(
            f"app.infrastructure.llm.{name}_provider.get_settings", lambda: settings
        )
    return {name: by_host[host] for name, (host, _) in VENDORS.items()}


@pytest.mark.parametrize("streaming", [False, True], ids=["whole", "streamed"])
async def test_the_generation_chain_follows_the_setting(
    apis: dict[str, FakeLLMApi], streaming: bool
) -> None:
    config = ConfigService(InMemoryConfig(), Settings(_env_file=None, **SETTINGS))
    factory = LLMProviderFactory(config)
    chunk = RetrievedChunk(uuid4(), uuid4(), "Revenue grew 12%.", "report.pdf", 3, 0.9)
    retriever = AsyncMock(spec=IRetriever)
    retriever.retrieve.return_value = [chunk]
    request = GenerationRequest("How did revenue do?", ChunkFilter(org_id="org-1"), top_k=5)

    for number, (active, api) in enumerate(apis.items()):
        api.pieces = [f"##Answer\nFrom {active} ", "[1]."]
        llm = {"active": active, "model": "claude-haiku-4-5", "temperature": 0.4, "max_tokens": 77}
        await config.set("llm", llm)

        builder = GenerationChainBuilder(retriever, await factory.get()).with_citations()
        if streaming:
            [*_, answer] = [part async for part in builder.build_streaming()(request)]
        else:
            answer = await builder.build().ainvoke(request)

        assert answer.markdown == (
            f"## Answer\nFrom {active} [1].\n\n## Sources\n\n- [1] `report.pdf`, page 3"
        )
        assert answer.tokens_used == 150
        [sent] = api.requests
        assert (sent.model, sent.temperature, sent.max_tokens) == ("claude-haiku-4-5", 0.4, 77)
        assert "Revenue grew 12%." in sent.prompt
        assert sum(len(other.requests) for other in apis.values()) == number + 1
