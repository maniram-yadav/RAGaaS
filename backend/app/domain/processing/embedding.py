"""`IEmbeddingProvider` — the abstraction for turning text into vectors.

Deliberately separate from the LLM text-generation interface (Interface
Segregation, plan §5): some LLM vendors offer no embeddings at all. Concrete
implementations live in `app.infrastructure.embeddings` and are resolved via
`app.core.embedding_provider_factory.EmbeddingProviderFactory`.
"""

from __future__ import annotations

from abc import ABC, abstractmethod

Vector = list[float]


class IEmbeddingProvider(ABC):
    """Strategy interface for embedding text.

    Vectors are only comparable with vectors from the same provider and model.
    Both methods raise `app.domain.processing.errors.EmbeddingProviderError`
    when the provider fails, never a vendor SDK exception.
    """

    @abstractmethod
    async def embed_documents(self, texts: list[str]) -> list[Vector]:
        """Return one vector per entry of `texts`, in the same order."""

    @abstractmethod
    async def embed_query(self, text: str) -> Vector:
        """Return the vector for a single search query."""
