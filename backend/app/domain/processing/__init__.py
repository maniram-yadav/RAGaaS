"""Processing domain: chunkers, embedders, column profiler."""

from app.domain.processing.chunking import (
    ChunkingConfig,
    ChunkingSettings,
    ChunkKind,
    DocumentChunk,
    TableRowRef,
)
from app.domain.processing.column_profile import ITabularProfileRepository, TabularColumnProfile
from app.domain.processing.column_selection import (
    MIN_CONFIDENCE,
    AnswerMode,
    ColumnSelection,
    ColumnSelectionStrategy,
    FallbackColumnSelector,
    load_column_profiles,
)
from app.domain.processing.embedding import IEmbeddingProvider, Vector
from app.domain.processing.embedding_column_selector import EmbeddingMatchColumnSelector
from app.domain.processing.errors import (
    ColumnSelectionError,
    EmbeddingProviderError,
    InvalidChunkingConfigError,
    InvalidColumnDescriptionsError,
    TabularAnswerError,
    VectorDimensionMismatchError,
    VectorStoreError,
)
from app.domain.processing.pipeline import BaseProcessingPipeline
from app.domain.processing.row_index import RowIndexer
from app.domain.processing.row_search import SerializedRowRetriever
from app.domain.processing.tabular_answer import (
    TabularAnswer,
    TabularAnswerer,
    UnresolvedPart,
)
from app.domain.processing.tabular_pipeline import TabularProcessingPipeline
from app.domain.processing.tabular_store import (
    AggregateFunction,
    Aggregation,
    FilterOperator,
    ITabularStore,
    RowFilter,
)
from app.domain.processing.text_pipeline import TextProcessingPipeline
from app.domain.processing.vector_store import ChunkFilter, IVectorStore, ScoredChunk

__all__ = [
    "MIN_CONFIDENCE",
    "AggregateFunction",
    "Aggregation",
    "AnswerMode",
    "BaseProcessingPipeline",
    "ChunkFilter",
    "ChunkKind",
    "ChunkingConfig",
    "ChunkingSettings",
    "ColumnSelection",
    "ColumnSelectionError",
    "ColumnSelectionStrategy",
    "DocumentChunk",
    "EmbeddingMatchColumnSelector",
    "EmbeddingProviderError",
    "FallbackColumnSelector",
    "FilterOperator",
    "IEmbeddingProvider",
    "ITabularProfileRepository",
    "ITabularStore",
    "IVectorStore",
    "InvalidChunkingConfigError",
    "InvalidColumnDescriptionsError",
    "RowFilter",
    "RowIndexer",
    "ScoredChunk",
    "SerializedRowRetriever",
    "TableRowRef",
    "TabularAnswer",
    "TabularAnswerError",
    "TabularAnswerer",
    "TabularColumnProfile",
    "TabularProcessingPipeline",
    "TextProcessingPipeline",
    "UnresolvedPart",
    "Vector",
    "VectorDimensionMismatchError",
    "VectorStoreError",
    "load_column_profiles",
]
