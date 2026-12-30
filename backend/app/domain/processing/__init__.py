"""Processing domain: chunkers, embedders, column profiler."""

from app.domain.processing.chunking import ChunkingConfig, ChunkingSettings, DocumentChunk
from app.domain.processing.column_profile import ITabularProfileRepository, TabularColumnProfile
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.errors import (
    EmbeddingProviderError,
    InvalidChunkingConfigError,
    InvalidColumnDescriptionsError,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.processing.tabular_pipeline import TabularProcessingPipeline
from app.domain.processing.text_pipeline import TextProcessingPipeline
from app.domain.processing.vector_store import ChunkFilter, IVectorStore, ScoredChunk

__all__ = [
    "BaseProcessingPipeline",
    "ChunkFilter",
    "ChunkingConfig",
    "ChunkingSettings",
    "DocumentChunk",
    "EmbeddingProviderError",
    "IEmbeddingProvider",
    "ITabularProfileRepository",
    "IVectorStore",
    "InvalidChunkingConfigError",
    "InvalidColumnDescriptionsError",
    "ScoredChunk",
    "TabularColumnProfile",
    "TabularProcessingPipeline",
    "TextProcessingPipeline",
    "Vector",
    "VectorDimensionMismatchError",
    "VectorStoreError",
]
