"""Retrieval domain: retriever strategies."""

from app.domain.retrieval.retriever import IRetriever, RetrievedChunk
from app.domain.retrieval.semantic import SemanticRetriever
from app.domain.retrieval.tabular import TableResult, TabularFirstRetriever, TabularRetriever

__all__ = [
    "IRetriever",
    "RetrievedChunk",
    "SemanticRetriever",
    "TableResult",
    "TabularFirstRetriever",
    "TabularRetriever",
]
