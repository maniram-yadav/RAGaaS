# Embeddings and vector store

## Overview

Turns text into vectors behind a swappable interface, implementing the embedding step of plan §4.2 and the
Interface Segregation row of plan §5. OpenAI is the first provider. **Nothing calls this yet:** the vector
store arrives in STORY-017, and STORY-018 connects both to the chunking pipeline.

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

### Behaviour worth knowing

- **The embedding provider is selected separately from the chat provider.** The plan names no key for this.
  `llm.active` was not reused because Anthropic has no embeddings API, and because switching the chat
  model would silently change the embedding provider too.
- **Changing the embedding provider or model requires re-embedding all documents.** Vectors from different
  models are not comparable and may differ in length. Nothing enforces this yet.
- Texts are sent in batches of 256 to stay under OpenAI's limit on tokens per request.
- LangChain's local token counting is turned off, because it makes a blocking download from a second host
  on first use. A text over the model's input limit therefore fails with `EmbeddingProviderError` instead of
  being split and averaged. The default 1000-character chunks are far below that limit.

## Config knobs

- `system_config.llm.embedding_active` (default `openai`, env fallback `LLM_EMBEDDING_ACTIVE`)
- `system_config.llm.embedding_model` (default `text-embedding-3-small`, env fallback `LLM_EMBEDDING_MODEL`)
- `OPENAI_API_KEY` — env only, never in `system_config`

If the `llm` section in MongoDB omits either embedding key, the env fallback applies to that key.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/` (no network or Docker needed):

```
pytest tests/unit/core/test_embedding_provider_factory.py tests/unit/domain/processing/test_embedding.py tests/unit/infrastructure/embeddings -q
```

- `test_embedding_provider_factory.py` — selection from config, env fallback, independence from
  `llm.active`, runtime switching, unknown provider, missing key, key masking.
- `test_embedding.py` — the interface is abstract and has only the two embedding methods.
- `test_openai_provider.py` — the real SDK over a mocked HTTP transport: order, batching, empty input,
  error translation, no key leakage.

## Story references

- STORY-016 — `IEmbeddingProvider`, `OpenAIEmbeddingProvider`, `EmbeddingProviderFactory`.
