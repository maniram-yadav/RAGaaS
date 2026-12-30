# Retrieval

## Overview

Finds the stored chunks most relevant to a question, behind one swappable interface. This implements the
semantic part of plan §4.3. The [generation chain](generation-chain.md) of the
[chat endpoint](chat-endpoint.md) uses it. Hybrid search and re-ranking are not built.

## Interfaces / contracts

- `app.domain.retrieval.IRetriever` — async `retrieve(query, top_k, filters) -> list[RetrievedChunk]`, most
  relevant first. A new strategy is a new class implementing it.
- `app.domain.retrieval.RetrievedChunk` — `content` and `score` (higher is more relevant), plus what is needed
  to cite the source: `chunk_id`, `document_id`, `source` and `page` (1-indexed, `None` if not paginated).
- `app.domain.retrieval.TabularRetriever` and `TabularFirstRetriever` — answers from spreadsheets, see
  [tabular answer modes](tabular-answer-modes.md#in-chat).
- `app.domain.retrieval.SemanticRetriever` — embeds the query with `IEmbeddingProvider.embed_query` and
  searches with `IVectorStore.search`. Both are passed to its constructor and described in
  [embeddings and vector store](embeddings-and-vectorstore.md).

### Behaviour worth knowing

- **Tenant isolation:** `filters` is a required `ChunkFilter`, which can't be built without an `org_id`. The
  caller must take that `org_id` from the authenticated user, never from the request.
- A blank query or a `top_k` below 1 raises `ValueError` before the paid embedding request.
- `EmbeddingProviderError` and `VectorStoreError` reach the caller unchanged. No matches is an empty list.
- Rows of spreadsheets are only found if `filters.kind` asks for them, so `SemanticRetriever` doesn't
  return them in chat, see [row search](tabular-answer-modes.md#row-search).
- There is no minimum score: weak matches are returned if nothing better exists.
- The query must be embedded with the same provider and model as the stored chunks. A different model with the
  same vector length goes undetected.
- There is no retriever factory yet; callers build `SemanticRetriever` from the embedding and vector store
  factories.
- The retriever returns whatever the vector store holds; it doesn't check that the document still exists.
  [Deleting a document](document-upload.md#deleting-a-document) removes its vectors. Those of documents deleted before
  that was fixed are still found until the
  [cleanup](document-upload.md#cleaning-up-vectors-of-deleted-documents) is run.

## Config knobs

None of its own. The embedding provider and vector store it is given have
[theirs](embeddings-and-vectorstore.md#config-knobs).

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. The unit tests need no network or Docker; the integration test needs Docker:

```
pytest tests/unit/domain/retrieval -q
pytest tests/integration/vectorstore/test_semantic_retriever.py -q
```

- `test_semantic_retriever.py` (unit) — a fake store with canned results: order and source metadata, arguments
  passed on, required filters, invalid input, empty result, error propagation.
- `test_semantic_retriever.py` (integration) — live Qdrant with a fake embedding provider: best match first, and
  another tenant's identical text is never returned.

## Story references

- STORY-020 — `IRetriever`, `RetrievedChunk`, `SemanticRetriever`.
- STORY-033 — `TabularRetriever`, `TabularFirstRetriever`.
