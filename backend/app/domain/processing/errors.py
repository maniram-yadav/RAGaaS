"""Domain-level errors for the processing module."""

from __future__ import annotations


class InvalidChunkingConfigError(ValueError):
    """Raised when the configured chunk size/overlap can't produce valid chunks."""


class EmbeddingProviderError(Exception):
    """Raised when an `IEmbeddingProvider` is misconfigured or its request fails.

    The message is safe to log or store: implementations must never include
    credentials or raw vendor error text.
    """


class VectorStoreError(Exception):
    """Raised when an `IVectorStore` request fails.

    The message is safe to log or store: implementations must never include
    credentials or document content.
    """


class VectorDimensionMismatchError(VectorStoreError):
    """Raised when a vector's length differs from that of the stored vectors.

    Usually means the embedding provider/model was changed without
    re-embedding the stored documents. Retrying can't fix it.
    """

    def __init__(self, *, expected: int, actual: int) -> None:
        super().__init__(
            f"The vector store holds {expected}-dimensional vectors but got one with {actual} "
            "dimensions. If the embedding model was changed, stored documents must be re-embedded."
        )
        self.expected = expected
        self.actual = actual


class InvalidColumnDescriptionsError(Exception):
    """Raised when an LLM's answer doesn't describe exactly the columns asked for.

    The message holds neither the answer nor any column content.
    """

    def __init__(self, column_count: int) -> None:
        super().__init__(f"The LLM returned no usable descriptions for {column_count} columns")
        self.column_count = column_count


class ColumnSelectionError(Exception):
    """Raised when a `ColumnSelectionStrategy` can't give any answer, e.g. in an LLM outage.

    The message is safe to log: it holds neither the question nor an LLM's answer.
    """


class TabularAnswerError(Exception):
    """Raised when a `TabularAnswerer` can't work on a question, e.g. in an LLM outage.

    A question that was understood but can't be answered is not an error, see
    `TabularAnswer.unresolved`. The message is safe to log: it holds neither the
    question nor an LLM's answer.
    """
