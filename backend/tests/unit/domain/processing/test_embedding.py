"""`IEmbeddingProvider` stays abstract and embeddings-only (Interface Segregation)."""

from __future__ import annotations

import pytest

from app.domain.processing import IEmbeddingProvider


def test_interface_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError):
        IEmbeddingProvider()  # type: ignore[abstract]


def test_interface_exposes_only_the_two_embedding_methods() -> None:
    public = {name for name in vars(IEmbeddingProvider) if not name.startswith("_")}

    assert public == {"embed_documents", "embed_query"}
    assert IEmbeddingProvider.__abstractmethods__ == public
