"""`ILLMProvider` stays abstract, generation-only and unrelated to `IEmbeddingProvider`."""

from __future__ import annotations

import pytest

from app.domain.generation import ILLMProvider, LLMResponse
from app.domain.processing import IEmbeddingProvider
from app.infrastructure.embeddings.openai_provider import OpenAIEmbeddingProvider
from app.infrastructure.llm.openai_provider import OpenAIProvider


def test_interface_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        ILLMProvider()  # type: ignore[abstract]


def test_interface_exposes_only_text_generation() -> None:
    public = {name for name in vars(ILLMProvider) if not name.startswith("_")}

    assert public == {"generate", "stream"}
    assert ILLMProvider.__abstractmethods__ == {"generate"}


def test_llm_and_embedding_abstractions_are_separate() -> None:
    assert not issubclass(ILLMProvider, IEmbeddingProvider)
    assert not issubclass(IEmbeddingProvider, ILLMProvider)
    assert not issubclass(OpenAIProvider, IEmbeddingProvider)
    assert not issubclass(OpenAIEmbeddingProvider, ILLMProvider)


async def test_a_provider_that_cannot_stream_yields_its_response_as_one_piece() -> None:
    calls: list[tuple[str, float | None, int | None]] = []

    class Plain(ILLMProvider):
        async def generate(
            self, prompt: str, *, temperature: float | None = None, max_tokens: int | None = None
        ) -> LLMResponse:
            calls.append((prompt, temperature, max_tokens))
            return LLMResponse("Hi", tokens_used=3)

    pieces = [piece async for piece in Plain().stream("hello", temperature=0, max_tokens=9)]

    assert pieces == ["Hi", LLMResponse("Hi", tokens_used=3)]
    assert calls == [("hello", 0, 9)]
