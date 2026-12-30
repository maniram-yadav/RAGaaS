# LLM providers

## Overview

Generates text from a prompt behind one swappable interface. This implements the `ILLMProvider` part of plan
§4.4, with OpenAI as the first provider. The [generation chain](generation-chain.md) is its first
consumer.

## Interfaces / contracts

- `app.domain.generation.ILLMProvider` — async `generate(prompt, *, temperature=None, max_tokens=None) -> LLMResponse`.
  The two optional parameters override the configured values for that call only. Text generation only;
  embeddings have [their own interface](embeddings-and-vectorstore.md).
- `ILLMProvider.stream(prompt, *, temperature=None, max_tokens=None)` — async generator yielding the text in pieces,
  then the complete `LLMResponse`. An error may follow pieces already yielded. Closing the generator must stop the
  request. The default yields the result of `generate` as one piece, so only providers that can stream override it.
- `app.domain.generation.LLMResponse` — `text` and `tokens_used`, the total of prompt and output tokens the
  provider reported. It is `None` if none was reported; a provider must never estimate it.
- `app.domain.generation.LLMProviderError` — raised for missing credentials, a failed request, or a response
  with no text. Its message is safe to log or store: it never holds the prompt, the API key or OpenAI's own
  error text, which can quote part of the key.
- `app.infrastructure.llm.openai_provider.OpenAIProvider` — uses `ChatOpenAI` from `langchain-openai`; `stream` uses
  the OpenAI SDK client inside it, because `ChatOpenAI.astream` does not close the connection when stopped early.
- `app.core.llm_provider_factory.LLMProviderFactory` — `await factory.get()` returns the active provider,
  reading `ConfigService` on every call. An unknown name raises `ValueError`. `get_llm_provider_factory()` is
  the cached accessor.
- `register_llm_provider(name)` — adding a provider is one new module using this decorator, plus one entry in
  `_LLM_PROVIDER_MODULES`.

### Behaviour worth knowing

- **Parameters are named** rather than the backlog's free-form `**params`, so a misspelled or
  unsupported parameter fails instead of being ignored. The model can't be overridden per call.
- **Streaming** asks OpenAI to report usage (`stream_options.include_usage`). A stream that ends without a finish
  reason was cut off, and is an error.
- A blank response (a refusal, the content filter) is an error. A response cut short by `max_tokens` is
  returned as is, with no signal to the caller.
- The tokens of a call that raises `LLMProviderError` are not reported, even if the vendor bills them.
- The pinned `langchain-openai` 0.2.1 sends the limit as `max_tokens`. OpenAI's reasoning models (such as the
  o-series) expect `max_completion_tokens` instead, so they are not supported as `llm.model` yet.

## Config knobs

- `system_config.llm.active` (default `openai`, env fallback `LLM_ACTIVE`). The other names listed in the
  config template are not registered yet and raise `ValueError`.
- `system_config.llm.model` (default `gpt-4o-mini`, env fallback `LLM_MODEL`)
- `system_config.llm.temperature` (default `0.2`, env fallback `LLM_TEMPERATURE`)
- `system_config.llm.max_tokens` (default `1024`, env fallback `LLM_MAX_TOKENS`)
- `OPENAI_API_KEY` — env only, never in `system_config`

If the `llm` section in MongoDB omits one of these keys, the env fallback applies to that key.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. No network or Docker needed:

```
pytest tests/unit/core/test_llm_provider_factory.py tests/unit/domain/generation tests/unit/infrastructure/llm -q
```

- `test_llm_provider_factory.py` — selection from config, configured values reaching the request, env fallback
  per key, independence from `llm.embedding_active`, runtime switching, unknown provider, missing key.
- `test_llm.py` — the interface is abstract, has only `generate` and `stream`, is unrelated to
  `IEmbeddingProvider`, and streams in one piece by default.
- `tests/unit/infrastructure/llm/test_openai_provider.py` — the real SDK over a mocked HTTP transport: request
  contents, per-call overrides, truncated and blank responses, error translation, no key leakage; for streaming also
  incremental pieces, usage, broken-off streams and closing the connection.

## Story references

- STORY-019 — `ILLMProvider`, `OpenAIProvider`, `LLMProviderFactory`.
- STORY-023 — `LLMResponse`; `generate` returned a plain `str` before.
- STORY-024A — `ILLMProvider.stream`.
