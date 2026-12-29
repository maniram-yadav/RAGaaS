"""Retrieval domain: retriever strategies."""

from app.domain.retrieval.retriever import IRetriever, RetrievedChunk
from app.domain.retrieval.semantic import SemanticRetriever

__all__ = ["IRetriever", "RetrievedChunk", "SemanticRetriever"]
