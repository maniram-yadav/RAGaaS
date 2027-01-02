# Embeddings and vector store

## Overview

Turns text into vectors, and stores and searches those vectors, behind two separate swappable interfaces.
This implements the embed and upsert steps of plan §4.2 and the Interface Segregation row of plan §5. OpenAI
is the first embedding provider and Qdrant the first vector store. The
[chunking pipeline](chunking-pipeline.md) uses both to store every processed document.

## Interfaces / contracts

- `app.domain.processing.IEmbeddingProvider` — async `embed_documents(texts) -> list[Vector]` (one vector
  per text, same order) and `embed_query(text) -> Vector`. `Vector` is `list[float]`. Embeddings only; text
  generation gets its own interface.
- `app.domain.processing.EmbeddingProviderError` — the error providers raise for missing credentials or a
  failed request. Its message is safe to log or store: it holds the error type, HTTP status and error code,
  never OpenAI's own text, which can quote part of the API key.
- `app.infrastructure.embeddings.openai_provider.OpenAIEmbeddingProvider` — uses `langchain-openai`.
- `app.core.embedding_provider_factory.EmbeddingProviderFactory` — `await factory.get()` returns the active
  provider, reading `ConfigService` on every call. An unknown name raises `ValueError`.
  `get_embedding_provider_factory()` is the cached accessor.
- `register_embedding_provider(name)` — adding a provider is one new module using this decorator, plus one
  entry in `_EMBEDDING_PROVIDER_MODULES`.
- `app.domain.processing.IVectorStore` — async `upsert(chunks, vectors)`,
  `search(query_vector, top_k, filters) -> list[ScoredChunk]` (most similar first),
  `delete(doc_id, org_id)` and `list_documents(org_id) -> dict[UUID, str]` (id and source name of every document
  with stored chunks).
- `app.domain.processing.ChunkFilter` — required `org_id`, plus optional `doc_id`, `chunk_id`, `source`,
  `page` and `table_name`. Every field that is set must match. `kind` is `ChunkKind.TEXT` by default,
  `ChunkKind.TABLE_ROW` for spreadsheet rows, or `None` for both.
- `app.domain.processing.ScoredChunk` — a `DocumentChunk` and its `score` (higher is closer).
- `app.domain.processing.VectorStoreError` — raised when the store fails; its message never holds stored
  content. The subclass `VectorDimensionMismatchError` means a vector has the wrong length.
- `app.infrastructure.vectorstore.qdrant.QdrantVectorStore` — uses `qdrant-client` with cosine similarity.
- `app.core.vector_store_factory.VectorStoreFactory` — `await factory.get()` returns the active store. Same
  registry pattern: `register_vector_store(name)` plus one entry in `_VECTOR_STORE_MODULES`.
  `get_vector_store_factory()` is the cached accessor.

### Behaviour worth knowing

- **The embedding provider is selected separately from the chat provider.** The plan names no key for this.
  `llm.active` was not reused because Anthropic has no embeddings API, and because switching the chat
  model would silently change the embedding provider too.
- **Changing the embedding provider or model requires re-embedding all documents.** Vectors from different
  models are not comparable and may differ in length. The vector store rejects a different length with
  `VectorDimensionMismatchError`, but a different model with the *same* length goes undetected.
- Texts are sent in batches of 256 to stay under OpenAI's limit on tokens per request.
- LangChain's local token counting is turned off, because it makes a blocking download from a second host
  on first use. A text over the model's input limit therefore fails with `EmbeddingProviderError` instead of
  being split and averaged. The default 1000-character chunks are far below that limit.
- **Tenant isolation:** all tenants share one Qdrant collection, `document_chunks`. Every search, delete and
  listing filters on `org_id`; `ChunkFilter` can't be built without one, so an unscoped query can't be expressed.
- **`upsert` takes the vectors as a second list**, and `delete` takes an `org_id`; the backlog's signatures
  have neither. `DocumentChunk` holds no vector, and a delete by document id alone would not be scoped.
- **Spreadsheet rows share the collection but are only found if asked for** with `kind`. Their points also have a
  `kind`, `table_name` and `row_index`; a point without a `kind` is text, so nothing had to be migrated. `delete` and
  `list_documents` cover both kinds. See [row search](tabular-answer-modes.md#row-search).
- The collection is created on the first upsert, sized to that vector. Before that, searches return nothing
  and deletes do nothing.
- Upserting a chunk again overwrites it. If a reprocessed document yields *fewer* chunks, the old extra ones
  stay until `delete` is called for that document. The chunking pipeline does so before every upsert.
- The Qdrant client is shared per process and must be used from one event loop, like the Postgres pool.

## Config knobs

- `system_config.llm.embedding_active` (default `openai`, env fallback `LLM_EMBEDDING_ACTIVE`)
- `system_config.llm.embedding_model` (default `text-embedding-3-small`, env fallback `LLM_EMBEDDING_MODEL`)
- `OPENAI_API_KEY` — env only, never in `system_config`
- `system_config.vectorstore.active` (default `qdrant`, env fallback `VECTORSTORE_ACTIVE`)
- `QDRANT_URL`, `QDRANT_API_KEY` — env only

If the `llm` section in MongoDB omits either embedding key, the env fallback applies to that key.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. The unit tests need no network or Docker:

```
pytest tests/unit/core/test_embedding_provider_factory.py tests/unit/domain/processing/test_embedding.py tests/unit/infrastructure/embeddings -q
pytest tests/unit/core/test_vector_store_factory.py tests/unit/domain/processing/test_vector_store.py tests/unit/infrastructure/vectorstore -q
```

The integration tests need Docker; they start Qdrant v1.11.0, the version in `docker-compose.yml`:

```
pytest tests/integration/vectorstore -q
```

- `test_embedding_provider_factory.py` — selection from config, env fallback, independence from
  `llm.active`, runtime switching, unknown provider, missing key, key masking.
- `test_embedding.py` — the interface is abstract and has only the two embedding methods.
- `test_openai_provider.py` — the real SDK over a mocked HTTP transport: order, batching, empty input,
  error translation, no key leakage.
- `test_vector_store_factory.py` — selection from config, env fallback, runtime switching, unknown store.
- `tests/unit/domain/processing/test_vector_store.py` — the domain contract.
- `tests/unit/infrastructure/vectorstore/test_qdrant.py` — the real client over a mocked HTTP transport:
  batching, no partial write on a bad vector, creation race, `org_id` always sent, error translation.
- `tests/contract/test_vector_store.py` — the contract of `IVectorStore` on a live Qdrant: round trip, filtering on every
  metadata field, tenant isolation for search and delete, overwriting, dimension mismatch, empty store.
- `tests/contract/test_embedding_provider.py` — the contract of `IEmbeddingProvider`.
- `tests/integration/vectorstore/test_qdrant_vector_store.py` — live Qdrant: cosine scores, and the store built by the
  factory.

## Story references

- STORY-016 — `IEmbeddingProvider`, `OpenAIEmbeddingProvider`, `EmbeddingProviderFactory`.
- STORY-017 — `IVectorStore`, `QdrantVectorStore`, `VectorStoreFactory`.
- STORY-018 — first use of both, by `TextProcessingPipeline`.
- STORY-032 — `ChunkKind`, `TableRowRef`, `DocumentChunk.row`, and the filters `kind` and `table_name`.
- Fix outside the backlog — `IVectorStore.list_documents`, for the
  [orphaned vector cleanup](document-upload.md#cleaning-up-vectors-of-deleted-documents).
