"""Domain-level errors for the processing module."""

from __future__ import annotations


class InvalidChunkingConfigError(ValueError):
    """Raised when the configured chunk size/overlap can't produce valid chunks."""


class EmbeddingProviderError(Exception):
    """Raised when an `IEmbeddingProvider` is misconfigured or its request fails.

    The message is safe to log or store: implementations must never include
    credentials or raw vendor error text.
    """
