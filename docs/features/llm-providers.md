# LLM providers

## Overview

Generates text from a prompt behind one swappable interface. This implements the `ILLMProvider` part of plan
§4.4, with four providers: OpenAI, Anthropic, Azure OpenAI and Ollama. The
[generation chain](generation-chain.md) is its first consumer.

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
  with no text. Its message is safe to log or store: it never holds the prompt, the API key or the vendor's own
  error text, which can quote part of the key.
- `app.infrastructure.llm.base.BaseLLMProvider` — Template Method with the vendor-independent part of the contract:
  parameter defaults, error translation, and which responses are complete. A provider implements `_request`,
  `_request_stream` and `_describe`.
- The providers, all in `app.infrastructure.llm`. `generate` uses the LangChain chat model; `stream` uses the vendor's
  SDK client inside it, because LangChain's `astream` does not close the connection when stopped early.

  | `llm.active` | Class | LangChain class | `llm.model` is |
  |---|---|---|---|
  | `openai` | `OpenAIProvider` | `ChatOpenAI` | a model name |
  | `azure_openai` | `AzureOpenAIProvider` | `ChatOpenAI`, pointed at Azure's `v1` API | the deployment's name |
  | `anthropic` | `AnthropicProvider` | `ChatAnthropic` | a model name |
  | `ollama` | `OllamaProvider` | `ChatOllama` | a model already pulled on the server |
- `app.core.llm_provider_factory.LLMProviderFactory` — `await factory.get()` returns the active provider,
  reading `ConfigService` on every call. An unknown name raises `ValueError`. `get_llm_provider_factory()` is
  the cached accessor.
- `register_llm_provider(name)` — adding a provider is one new module using this decorator, plus one entry in
  `_LLM_PROVIDER_MODULES`.

### Behaviour worth knowing

- **Parameters are named** rather than the backlog's free-form `**params`, so a misspelled or
  unsupported parameter fails instead of being ignored. The model can't be overridden per call.
- **Switching** `llm.active` usually means changing `llm.model` too. Embeddings don't follow: they have
  `llm.embedding_active`.
- **Streaming** asks OpenAI to report usage (`stream_options.include_usage`). A stream that ends without a finish
  reason was cut off, and is an error.
- A blank response (the content filter) is an error, and so is a refusal by Claude, even after some text. A response
  cut short by `max_tokens` is returned as is, with no signal to the caller.
- The tokens of a call that raises `LLMProviderError` are not reported, even if the vendor bills them.
- **OpenAI and Azure reasoning models are not supported yet** (the o-series, GPT-5). They reject `max_tokens` and
  `temperature`, which are always sent. Azure upgrades some `gpt-4o` deployments to `gpt-5.1` by itself when the old
  model retires, which would make every request fail; the deployment's `versionUpgradeOption` controls this.
- **Claude models from 4.7 on have no temperature** and reject requests that set one, so it is left out for them,
  including per-call overrides.
- **Claude models that think by default** (Sonnet 5, Opus 5, Haiku 5.5 and later) spend part of `max_tokens` on
  thinking. A low limit can leave no text, which is an error. The limits fixed in code are low: 20 tokens for
  intent classification, 500 for column selection, 100 per column for column profiling. Of these, a failed column
  profile has no fallback. `claude-haiku-4-5` and `claude-sonnet-4-6` don't think unless asked to.
- **Ollama** is told not to think (`think: false`); a model that can't stop thinking still spends tokens on it. Its
  server silently drops the start of a prompt longer than its context, which is only 4k tokens on small GPUs; raise
  `OLLAMA_CONTEXT_LENGTH` on the server. Failed requests are not retried, unlike with the other three.
- Azure needs an API key; Microsoft Entra ID is not supported.

## Config knobs

- `system_config.llm.active` (default `openai`, env fallback `LLM_ACTIVE`): `openai`, `anthropic`, `azure_openai` or
  `ollama`. Any other name raises `ValueError`.
- `system_config.llm.model` (default `gpt-4o-mini`, env fallback `LLM_MODEL`)
- `system_config.llm.temperature` (default `0.2`, env fallback `LLM_TEMPERATURE`)
- `system_config.llm.max_tokens` (default `1024`, env fallback `LLM_MAX_TOKENS`)
- Env only, never in `system_config`: `OPENAI_API_KEY`; `ANTHROPIC_API_KEY`; `AZURE_OPENAI_API_KEY` and
  `AZURE_OPENAI_ENDPOINT`; `OLLAMA_BASE_URL` (default `http://localhost:11434`). Only the active provider's are needed.

If the `llm` section in MongoDB omits one of these keys, the env fallback applies to that key.

See [docs/reference/configuration.md](../reference/configuration.md) for the full precedence rule.

## Testing

Run from `backend/`. No network or Docker needed, and no vendor is ever called:

```
pytest tests/contract/test_llm_provider.py tests/contract/test_llm_provider_switch.py -q
pytest tests/unit/core/test_llm_provider_factory.py tests/unit/domain/generation tests/unit/infrastructure/llm -q
```

- `tests/contract/test_llm_provider.py` — the `ILLMProvider` contract, run against all four providers: Markdown
  returned unchanged, parameters and their overrides, token counts, blank and truncated responses, error translation
  without leaks, and streaming. The real SDKs run over a mocked HTTP transport.
- `tests/contract/llm_backends.py` — the fake vendor APIs. Another provider is one more fake and one more subclass.
- `tests/contract/test_llm_provider_switch.py` — changing only `system_config.llm` moves the same generation chain
  from vendor to vendor.
- `test_llm_provider_factory.py` — selection from config, configured values reaching the request, env fallback
  per key, independence from `llm.embedding_active`, runtime switching, unknown provider, missing key.
- `test_llm.py` — the interface is abstract, has only `generate` and `stream`, is unrelated to
  `IEmbeddingProvider`, and streams in one piece by default.
- `tests/unit/infrastructure/llm/test_openai_provider.py` — the real SDK over a mocked HTTP transport: request
  contents, per-call overrides, truncated and blank responses, error translation, no key leakage; for streaming also
  incremental pieces, usage, broken-off streams and closing the connection.
- `test_anthropic_provider.py`, `test_azure_openai_provider.py`, `test_ollama_provider.py` (same folder) — what is
  specific to each: temperature support, thinking and refusals; the endpoint; connections and incomplete replies.

## Story references

- STORY-019 — `ILLMProvider`, `OpenAIProvider`, `LLMProviderFactory`.
- STORY-023 — `LLMResponse`; `generate` returned a plain `str` before.
- STORY-024A — `ILLMProvider.stream`.
- STORY-048 — `AnthropicProvider`, `AzureOpenAIProvider`, `OllamaProvider`, and the contract tests.
