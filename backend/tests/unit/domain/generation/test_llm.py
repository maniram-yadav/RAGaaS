"""`ILLMProvider` stays abstract, generation-only and unrelated to `IEmbeddingProvider`."""

from __future__ import annotations

import pytest

from app.domain.generation import ILLMProvider
from app.domain.processing import IEmbeddingProvider
from app.infrastructure.embeddings.openai_provider import OpenAIEmbeddingProvider
from app.infrastructure.llm.openai_provider import OpenAIProvider


def test_interface_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        ILLMProvider()  # type: ignore[abstract]


def test_interface_exposes_only_generate() -> None:
    public = {name for name in vars(ILLMProvider) if not name.startswith("_")}

    assert public == {"generate"}
    assert ILLMProvider.__abstractmethods__ == public


def test_llm_and_embedding_abstractions_are_separate() -> None:
    assert not issubclass(ILLMProvider, IEmbeddingProvider)
    assert not issubclass(IEmbeddingProvider, ILLMProvider)
    assert not issubclass(OpenAIProvider, IEmbeddingProvider)
    assert not issubclass(OpenAIEmbeddingProvider, ILLMProvider)
